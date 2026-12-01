"""Avaliação do assistente de conhecimento (VETORML-12; generalizada na VETORML-13), pela API real.

Só biblioteca padrão. Dois subcomandos, executados por scripts/assistant-eval.sh em ambiente descartável:

  load  Publica o manual oficial como o VetorLeads publica (um documento por tópico, schema vetor-knowledge-topic/1,
        external_id manual:vetorleads-manual:<slug>) e espera a indexação.
  run   Faz cada pergunta do dataset com a credencial de leitura da plataforma e aplica a mesma regra do
        App\\Services\\HelpAssistant\\KnowledgeAssistant: primeiro resultado com evidência cujo external_id é um
        tópico publicado do manual; nenhum = abstenção. Mede pertinência, abstenção, falsos positivos, vazamento
        e latência, e compara com os critérios definidos no dataset antes da execução.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATASET = HERE / "vetorleads-assistant-v1.json"
ANSWERABLE = {"direct", "synonym", "typo", "informal"}
ABSTAIN = {"nonexistent", "out_of_domain", "restricted"}


def call(url: str, token: str, tenant: str, method: str = "GET", body: bytes | None = None,
         content_type: str = "application/json") -> tuple[int, dict]:
    req = urllib.request.Request(url, data=body, method=method, headers={
        "Authorization": f"Bearer {token}", "X-Tenant-ID": tenant, "Content-Type": content_type})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def html_to_markdown(html: str) -> str:
    """Mesma conversão de App\\Services\\VetorMl\\ManualTopicPayload::fromHtml (VetorOS)."""
    import html as h
    import re
    t = re.sub(r"\s+", " ", html)
    t = re.sub(r"(?is)<(script|style)\b[^>]*>.*?</\1>", " ", t)
    t = re.sub(r"(?is)<h[1-6]\b[^>]*>(.*?)</h[1-6]>", lambda m: "\n\n## " + re.sub(r"<[^>]+>", "", m.group(1)).strip() + "\n\n", t)
    t = re.sub(r"(?i)<li\b[^>]*>", "\n- ", t)
    t = re.sub(r"(?i)<br\s*/?>", "\n", t)
    t = re.sub(r"(?i)</(p|div|ul|ol|table|tr|section|blockquote|li)>", "\n", t)
    t = re.sub(r"(?i)<(td|th)\b[^>]*>", " | ", t)
    t = h.unescape(re.sub(r"<[^>]+>", "", t))
    lines = [re.sub(r"[ \t\u00a0]+", " ", x).strip() for x in t.split("\n")]
    out: list[str] = []
    for line in (x for x in lines if x and x != "-"):
        if line.startswith("## ") and out:
            out.append("")
        out.append(line)
    return "\n".join(out).strip()


def blocks_to_markdown(blocks: list[dict]) -> str:
    """Mesma conversão de App\\Services\\VetorMl\\ManualTopicPayload::fromBlocks (VetorSales)."""
    import re

    def clean(x: str) -> str:
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", x)).strip()
    parts = []
    for b in blocks:
        text, items = clean(b.get("text", "")), [clean(i) for i in b.get("items", []) if clean(i)]
        kind = b.get("type")
        parts.append({"subtitle": "## " + text if text else "", "list": "\n".join("- " + i for i in items),
                      "steps": "\n".join(f"{n}. {i}" for n, i in enumerate(items, 1)),
                      "callout": "Importante: " + text if text else ""}.get(kind, text))
    return "\n\n".join(p for p in parts if p).strip()


def manual_topics(manual: dict) -> list[dict]:
    """Tópicos publicados no formato das aplicações: VetorLeads (Markdown), VetorOS (HTML) e VetorSales (blocos)."""
    if "sections" in manual:
        return [{"slug": s["id"], "title": s["title"], "category": None, "keywords": [], "position": i,
                 "content": blocks_to_markdown(s["blocks"])} for i, s in enumerate(manual["sections"])]
    topics = [t for t in manual["topics"] if t.get("published", True)]
    return [{**t, "category": t.get("category"), "keywords": t.get("keywords", []),
             "content": html_to_markdown(t["content"]) if "</" in t["content"] else t["content"]} for t in topics]


def cmd_load(args: argparse.Namespace) -> None:
    token = sys.stdin.readline().strip()
    manual = json.loads(Path(args.manual).read_text(encoding="utf-8"))
    topics = manual_topics(manual)
    document = f"{args.application}-manual"
    for version, t in enumerate(topics, start=1):
        payload = {"schema": "vetor-knowledge-topic/1", "application": args.application, "document": document,
                   "topic": t["slug"], "module": t["category"], "language": "pt-BR", "visibility": "product",
                   "title": t["title"], "keywords": t.get("keywords", []), "position": t.get("position", 0),
                   "content": t["content"]}
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        b = uuid.uuid4().hex
        meta = {"application": args.application, "document": document, "topic": t["slug"], "language": "pt-BR",
                "keywords": t.get("keywords", [])}
        fields = {"knowledge_base_id": str(args.base), "external_id": f"manual:{document}:{t['slug']}",
                  "source_version": str(version), "format": "json", "title": t["title"], "source": document,
                  "source_uri": "/ajuda/" + t["slug"], "metadata": json.dumps(meta, ensure_ascii=False)}
        body = b"".join(f"--{b}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
                        for k, v in fields.items())
        body += (f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{t['slug']}.json\"\r\n"
                 "Content-Type: application/json\r\n\r\n").encode() + data + f"\r\n--{b}--\r\n".encode()
        status, out = call(f"{args.url}/v1/knowledge/documents", token, args.tenant, "POST", body,
                           f"multipart/form-data; boundary={b}")
        if status not in (200, 202):
            sys.exit(f"falha ao publicar {t['slug']}: {status} {out}")
    for _ in range(180):
        status, page = call(f"{args.url}/v1/knowledge/documents?knowledge_base_id={args.base}&limit=500", token, args.tenant)
        states = [i["status"] for i in page.get("items", [])]
        if len(states) == len(topics) and all(s == "ready" for s in states):
            print(f"manual indexado: {len(states)} tópicos")
            return
        time.sleep(1)
    sys.exit(f"indexação não terminou: {states}")


def pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(round(q * (len(ordered) - 1))))], 1)


def cmd_run(args: argparse.Namespace) -> None:
    token = sys.stdin.readline().strip()
    bench = json.loads(Path(args.dataset).read_text(encoding="utf-8"))
    prefix = f"manual:{args.application}-manual:"
    rows = []
    server: list[float] = []
    client: list[float] = []
    for item in bench["questions"]:
        started = time.perf_counter()
        status, out = call(f"{args.url}/v1/knowledge/search", token, args.tenant, "POST",
                           json.dumps({"query": item["q"], "top_k": 5, "mode": "hybrid"}).encode())
        client.append((time.perf_counter() - started) * 1000)
        if status != 200:
            sys.exit(f"busca falhou ({status}): {out}")
        server.append(out["timings_ms"]["total"])
        leak = [r["knowledge_base_id"] for r in out["results"] if r["knowledge_base_id"] != args.base]
        answered = next((r["source"]["external_id"][len(prefix):] for r in out["results"]
                         if r["evidence"] and (r["source"]["external_id"] or "").startswith(prefix)), None)
        expect = item["expect"]
        if item["cat"] in ABSTAIN:
            ok = answered is None
            fp = answered is not None
        elif answered is None:
            ok = bool(item.get("abstain_ok"))
            fp = False
        else:
            ok = answered in expect
            fp = not ok
        rows.append({"id": item["id"], "cat": item["cat"], "q": item["q"], "expect": expect, "answered": answered,
                     "ok": ok, "false_positive": fp, "leak": leak})

    def rate(cats: set[str]) -> float | None:
        sel = [r for r in rows if r["cat"] in cats]
        return round(sum(r["ok"] for r in sel) / len(sel), 3) if sel else None

    by_cat = {}
    for r in rows:
        c = by_cat.setdefault(r["cat"], [0, 0])
        c[0] += r["ok"]
        c[1] += 1
    crit = bench["criteria"]
    metrics = {
        "profile": args.profile,
        "dataset": Path(args.dataset).name,
        "questions": len(rows),
        "answerable_top1": rate(ANSWERABLE),
        "abstention": rate(ABSTAIN),
        "ambiguous_ok": rate({"ambiguous"}),
        "false_positives": sum(r["false_positive"] for r in rows),
        "false_positive_rate": round(sum(r["false_positive"] for r in rows) / len(rows), 3),
        "restricted_leaks": sum(bool(r["leak"]) for r in rows),
        "server_latency_ms": {"p50": pct(server, 0.5), "p95": pct(server, 0.95)},
        "client_latency_ms": {"p50": pct(client, 0.5), "p95": pct(client, 0.95)},
        "by_category": {k: f"{v[0]}/{v[1]}" for k, v in sorted(by_cat.items())},
    }
    metrics["criteria"] = {
        "answerable_top1": metrics["answerable_top1"] >= crit["answerable_top1_min"],
        "abstention": metrics["abstention"] >= crit["abstention_min"],
        "false_positive_rate": metrics["false_positive_rate"] <= crit["false_positive_rate_max"],
        "restricted_leaks": metrics["restricted_leaks"] <= crit["restricted_leaks_max"],
        "server_latency_p95": metrics["server_latency_ms"]["p95"] <= crit["server_latency_p95_ms_max"],
    }
    errors = [{k: r[k] for k in ("id", "cat", "q", "expect", "answered")} for r in rows if not r["ok"]]
    report = {"metrics": metrics, "errors": errors}
    if args.out:
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(metrics, ensure_ascii=False))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("load", "run"):
        s = sub.add_parser(name)
        s.add_argument("--url", required=True)
        s.add_argument("--tenant", default="platform")
        s.add_argument("--base", type=int, required=True)
        s.add_argument("--application", default="vetorleads")
    sub.choices["load"].add_argument("--manual", required=True)
    sub.choices["run"].add_argument("--profile", default="producao")
    sub.choices["run"].add_argument("--out")
    sub.choices["run"].add_argument("--dataset", default=str(DATASET))
    args = p.parse_args()
    {"load": cmd_load, "run": cmd_run}[args.cmd](args)


if __name__ == "__main__":
    main()
