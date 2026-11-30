"""Worker da fila de ingestão (fila persistente no próprio PostgreSQL).

- Reserva com FOR UPDATE SKIP LOCKED e lease (locked_until): se o container cair no meio, o trabalho volta à fila
  quando o lease vence e é reprocessado de forma idempotente.
- Falhas transitórias: nova tentativa com espera exponencial até max_attempts. Falhas do documento: falha final.
- Um único processo e um único modelo carregado; SIGTERM termina o trabalho atual antes de sair.

Uso: python -m vetorml.worker [--once]
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
import logging
import os
import signal
import socket
import time
from pathlib import Path

from sqlalchemy import Engine, func, select, text
from sqlalchemy.orm import Session

from vetorml.config import Settings
from vetorml.db import build_engine
from vetorml.knowledge.embeddings import CANDIDATES, EmbeddingProvider, get_provider
from vetorml.knowledge.pipeline import (
    PermanentError,
    mark_version_failed,
    next_pending_version,
    process_version,
)
from vetorml.knowledge.service import audit
from vetorml.logging import configure_logging
from vetorml.models import EmbeddingModel, KnowledgeDocument, KnowledgeIngestionJob

logger = logging.getLogger("vetorml.worker")
HEARTBEAT = Path(os.environ.get("VETORML_WORKER_HEARTBEAT", "/tmp/worker-heartbeat"))
WORKER_ID = f"{socket.gethostname()}:{os.getpid()}"

_CLAIM = text("""
UPDATE vetorml.knowledge_ingestion_jobs j
   SET status = 'running', attempts = j.attempts + 1, locked_by = :w,
       locked_until = now() + make_interval(secs => :lease), started_at = coalesce(j.started_at, now())
 WHERE j.id = (
        SELECT id FROM vetorml.knowledge_ingestion_jobs
         WHERE ((status = 'queued' AND run_after <= now()) OR (status = 'running' AND locked_until < now()))
           AND attempts < max_attempts
         ORDER BY run_after, id
         FOR UPDATE SKIP LOCKED
         LIMIT 1)
RETURNING j.id
""")

# Trabalhos cujo lease venceu depois da última tentativa permitida: falha definitiva.
_EXPIRE = text("""
UPDATE vetorml.knowledge_ingestion_jobs
   SET status = 'failed', finished_at = now(), locked_by = NULL, locked_until = NULL,
       last_error = coalesce(last_error, 'lease expirado após a última tentativa')
 WHERE status = 'running' AND locked_until < now() AND attempts >= max_attempts
""")


class Worker:
    def __init__(self, settings: Settings, engine: Engine, provider: EmbeddingProvider) -> None:
        self.settings = settings
        self.engine = engine
        self.provider = provider
        self.stopping = False
        with Session(engine) as s:
            self.model = check_model(s, provider)

    def heartbeat(self) -> None:
        try:
            HEARTBEAT.write_text(str(int(time.time())))
        except OSError:
            pass

    def claim(self) -> int | None:
        with Session(self.engine) as s, s.begin():
            s.execute(_EXPIRE)
            return s.scalar(_CLAIM, {"w": WORKER_ID, "lease": self.settings.job_lease_s})

    def run_once(self) -> bool:
        job_id = self.claim()
        if job_id is None:
            return False
        self.execute(job_id)
        return True

    def execute(self, job_id: int) -> None:
        started = time.perf_counter()
        with Session(self.engine, expire_on_commit=False) as s:
            job = s.get(KnowledgeIngestionJob, job_id)
            assert job is not None
            kind, doc_id, attempts, max_attempts = job.kind, job.document_id, job.attempts, job.max_attempts
            current_version: int | None = None
            try:
                result: dict[str, object] = {"versions": []}
                if kind == "purge":
                    deleted = s.execute(
                        text("DELETE FROM vetorml.knowledge_chunks WHERE document_id = :d "
                             "AND EXISTS (SELECT 1 FROM vetorml.knowledge_documents d WHERE d.id = :d "
                             "AND d.deleted_at IS NOT NULL)"), {"d": doc_id}).rowcount
                    result = {"deleted_chunks": deleted}
                else:
                    doc = s.get(KnowledgeDocument, doc_id)
                    assert doc is not None
                    targets: list[int] = []
                    if kind == "reindex" and doc.current_version_id is not None:
                        targets.append(doc.current_version_id)
                    seen: set[int] = set()
                    # Processa a versão pedida e, em seguida, qualquer versão mais nova que chegou nesse meio tempo.
                    while True:
                        vid = targets.pop(0) if targets else next_pending_version(s, doc_id)
                        if vid is None or vid in seen:
                            break
                        seen.add(vid)
                        current_version = vid
                        vr = process_version(s, self.settings, self.provider, self.model, vid)
                        s.commit()
                        result["versions"].append(asdict(vr))  # type: ignore[union-attr]
                        current_version = None
                self._finish(s, job_id, "succeeded", result=result)
                audit(s, "worker", f"job.{kind}.succeeded", "job", job_id, None, None, document_id=doc_id)
                s.commit()
                logger.info("trabalho concluído", extra={"fields": {
                    "job_id": job_id, "kind": kind, "document_id": doc_id,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1), "result": result}})
            except PermanentError as exc:
                s.rollback()
                if current_version is not None:
                    mark_version_failed(s, current_version, str(exc))
                self._finish(s, job_id, "failed", error=str(exc))
                audit(s, "worker", f"job.{kind}.failed", "job", job_id, None, None, document_id=doc_id, error=str(exc))
                s.commit()
                logger.warning("trabalho recusado", extra={"fields": {"job_id": job_id, "error": str(exc)}})
            except Exception as exc:  # noqa: BLE001 - falha transitória: nova tentativa controlada
                s.rollback()
                err = f"{type(exc).__name__}"
                if attempts >= max_attempts:
                    if current_version is not None:
                        mark_version_failed(s, current_version, "Falha no processamento após tentativas.")
                    self._finish(s, job_id, "failed", error=err)
                else:
                    backoff = 30 * 2 ** (attempts - 1)
                    s.execute(text(
                        "UPDATE vetorml.knowledge_ingestion_jobs SET status = 'queued', locked_by = NULL, "
                        "locked_until = NULL, last_error = :e, run_after = now() + make_interval(secs => :b) "
                        "WHERE id = :id"), {"e": err, "b": backoff, "id": job_id})
                s.commit()
                logger.exception("falha transitória", extra={"fields": {"job_id": job_id, "attempt": attempts,
                                                                         "error_type": err}})

    @staticmethod
    def _finish(s: Session, job_id: int, status: str, result: dict[str, object] | None = None,
                error: str | None = None) -> None:
        job = s.get(KnowledgeIngestionJob, job_id)
        assert job is not None
        job.status = status
        job.result = result
        job.last_error = error[:500] if error else None
        job.locked_by = None
        job.locked_until = None
        job.finished_at = func.now()  # type: ignore[assignment]

    def loop(self) -> None:
        logger.info("worker iniciado", extra={"fields": {"worker": WORKER_ID, "model": self.model.name}})
        while not self.stopping:
            self.heartbeat()
            try:
                worked = self.run_once()
            except Exception:  # noqa: BLE001 - banco fora do ar etc.: espera e tenta de novo
                logger.exception("falha ao reservar trabalho")
                worked = False
            if not worked:
                time.sleep(self.settings.worker_poll_s)
        logger.info("worker encerrado")


def check_model(session: Session, provider: EmbeddingProvider) -> EmbeddingModel:
    """Recusa processar se o modelo carregado não for exatamente o ativo no banco (evita misturar embeddings)."""
    model = session.scalar(select(EmbeddingModel).where(EmbeddingModel.active.is_(True)))
    spec = provider.spec
    if model is None or (model.name, model.revision, model.artifact_sha256, model.dimension) != (
        spec.key, spec.revision, spec.onnx_sha256, spec.dimension
    ):
        raise SystemExit("modelo carregado difere do modelo ativo em embedding_models; nada será processado")
    session.expunge(model)
    return model


def main() -> None:
    parser = argparse.ArgumentParser(prog="vetorml.worker")
    parser.add_argument("--once", action="store_true", help="processa a fila até esvaziar e sai")
    args = parser.parse_args()
    settings = Settings()
    configure_logging(settings.log_level)
    if settings.embedding_model not in CANDIDATES:
        raise SystemExit("VETORML_EMBEDDING_MODEL desconhecido")
    provider = get_provider(settings.embedding_model, str(settings.model_dir), settings.embed_threads)
    provider.batch_size = settings.embed_batch_size  # type: ignore[attr-defined]
    worker = Worker(settings, build_engine(settings, "vetorml-worker"), provider)

    def stop(_sig: int, _frame: object) -> None:
        worker.stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if args.once:
        while worker.run_once():
            pass
        return
    worker.loop()


if __name__ == "__main__":
    main()
