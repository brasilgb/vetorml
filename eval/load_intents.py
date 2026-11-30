"""Mede a API HTTP e seu processo em PostgreSQL descartável já provisionado."""
import argparse
import json
import os
import subprocess
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import numpy as np
from sqlalchemy import text
from sqlalchemy.orm import Session

from vetorml.config import get_settings
from vetorml.db import build_engine
from vetorml.models import ApiClient, Application, ClientTenantGrant
from vetorml.security import generate_token, hash_token


def process_sample(pid):
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    status = Path(f"/proc/{pid}/status").read_text().splitlines()
    rss_kib = int(next(line for line in status if line.startswith("VmRSS:")).split()[1])
    return rss_kib / 1024, (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")


def run(output, candidate):
    settings = get_settings()
    if settings.db_host != "127.0.0.1" or os.environ.get("VETORML_DISPOSABLE_LOAD_DB") != "1":
        raise ValueError("use exclusivamente o banco descartável do ensaio, no loopback")
    admin = build_engine(settings.model_copy(update={
        "db_user": "vetorml_migrator",
        "db_password_file": Path(os.environ["VETORML_TEST_MIGRATOR_PASSWORD_FILE"]),
    }), "vetorml-load-monitor")
    control = build_engine(settings.model_copy(update={
        "db_user": "postgres", "db_password_file": Path("/run/secrets/postgres_password"),
    }), "vetorml-load-control")
    token = generate_token()
    with Session(admin) as session, session.begin():
        session.add(Application(slug="load-test", name="Load Test"))
        session.flush()
        session.add(ApiClient(
            name="load-test", application_slug="load-test", token_hash=hash_token(token),
            permissions=["classification:classify", "decisions:evaluate"],
            tenants=[ClientTenantGrant(tenant_id="load-a")],
        ))
    manifest = json.loads((candidate / "manifest.json").read_text())
    env = dict(os.environ, VETORML_SUPERVISED_ARTIFACT=str(candidate / "model.json"),
               VETORML_SUPERVISED_SHA256=manifest["artifact_sha256"], VETORML_PRELOAD_MODEL="true")
    proc = subprocess.Popen(["uvicorn", "vetorml.main:app", "--host", "127.0.0.1", "--port", "8076",
                             "--limit-concurrency", "32", "--no-access-log"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        with httpx.Client(base_url="http://127.0.0.1:8076", timeout=8, headers={
                "Authorization": f"Bearer {token}", "X-Tenant-ID": "load-a"}) as client:
            for _ in range(120):
                if proc.poll() is not None:
                    raise RuntimeError("API desligou antes de ficar pronta")
                try:
                    if client.get("/ready").status_code == 200:
                        break
                except httpx.ConnectError:
                    pass
                time.sleep(0.25)
            else:
                raise RuntimeError("API não ficou pronta")

            def call(i):
                messages = ("Quero saber o valor da assinatura mensal.", "Meu pagamento ainda não consta.",
                            "Preciso remarcar a visita.", "A área do cliente mostra um erro ao entrar.")
                start = time.perf_counter()
                response = client.post("/v1/decisions/evaluate", json={"message": messages[i % len(messages)]})
                return response.status_code, 1000 * (time.perf_counter() - start), response

            code, _, warmup = call(0)
            assert code == 200 and warmup.json()["classifier_version"].endswith("@" + manifest["version"])
            idle_rss, _ = process_sample(proc.pid)
            phases = []
            for concurrency in (1, 4, 8, 16):
                with ThreadPoolExecutor(max_workers=concurrency) as pool, control.connect() as monitor:
                    _, cpu_before = process_sample(proc.pid)
                    started = time.perf_counter()
                    pending = [pool.submit(call, i) for i in range(100)]
                    rss_samples, open_db, active_db = [], [], []
                    while not all(task.done() for task in pending):
                        rss_samples.append(process_sample(proc.pid)[0])
                        opened, active = monitor.execute(text("""
                            SELECT count(*), count(*) FILTER (WHERE state <> 'idle')
                            FROM pg_stat_activity WHERE application_name = 'vetorml-api'
                        """)).one()
                        monitor.rollback()
                        open_db.append(opened)
                        active_db.append(active)
                        time.sleep(0.05)
                    observations = [task.result() for task in pending]
                    elapsed = time.perf_counter() - started
                    _, cpu_after = process_sample(proc.pid)
                statuses = Counter(code for code, _, _ in observations)
                timings = [duration for _, duration, _ in observations]
                phases.append({
                    "concurrency": concurrency, "requests": len(observations), "statuses": statuses,
                    "errors_fraction": 1 - statuses[200] / len(observations), "rps": len(observations) / elapsed,
                    "latency_ms": {f"p{p}": float(np.percentile(timings, p)) for p in (50, 95, 99)},
                    "api_cpu_seconds": cpu_after - cpu_before,
                    "api_cpu_cores_mean": (cpu_after - cpu_before) / elapsed,
                    "api_rss_mib_max_sampled": max(rss_samples, default=idle_rss),
                    "db_open_max_sampled": max(open_db, default=0),
                    "db_busy_max_sampled": max(active_db, default=0),
                })

            def state():
                return {path: client.get(path).status_code for path in ("/health", "/ready")}

            before = state()
            # O banco é exclusivo deste ensaio. O controle da falha usa a credencial descartável do PostgreSQL.
            with control.begin() as monitor:
                monitor.execute(text("REVOKE CONNECT ON DATABASE vetorml FROM PUBLIC, vetorml_api"))
            try:
                with control.begin() as monitor:
                    monitor.execute(text("""
                        SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                        WHERE datname = current_database() AND usename = 'vetorml_api'
                    """))
                during = state()
                unavailable_status = call(0)[0]
            finally:
                with control.begin() as monitor:
                    monitor.execute(text("GRANT CONNECT ON DATABASE vetorml TO vetorml_api"))
            after = state()
            recovery_status = call(0)[0]
            assert before == after == {"/health": 200, "/ready": 200}
            assert during == {"/health": 200, "/ready": 503}
            assert unavailable_status == 503 and recovery_status == 200
            output.write_text(json.dumps({
                "model": manifest["version"], "api_idle_rss_mib": idle_rss, "phases": phases,
                "pool": {"size": settings.db_pool_size, "max_overflow": settings.db_max_overflow},
                "availability": {"before": before, "during": during, "after": after,
                                 "decide_during": unavailable_status, "decide_after": recovery_status},
            }, indent=2) + "\n")
    finally:
        proc.terminate()
        proc.wait(timeout=15)
        admin.dispose()
        control.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    run(args.output, args.candidate)
