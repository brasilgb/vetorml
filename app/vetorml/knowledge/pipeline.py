"""Processamento de um documento: extrair → normalizar → fragmentar → embeddings → persistir → disponibilizar.

Idempotente: reprocessar a mesma versão apaga e regrava seus fragmentos na mesma transação em que a versão vira
'ready', então a busca nunca vê um estado parcial.
"""

from __future__ import annotations

import logging
import multiprocessing as mp
import resource
import time
from dataclasses import dataclass
from multiprocessing.connection import Connection as PipeConnection

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from vetorml.config import Settings
from vetorml.knowledge.chunking import chunk_segments, embedding_text
from vetorml.knowledge.embeddings import EmbeddingProvider
from vetorml.knowledge.extract import Extracted, Segment, extract
from vetorml.knowledge.formats import DocFormat, FormatError
from vetorml.models import EmbeddingModel, KnowledgeDocument, KnowledgeDocumentVersion

logger = logging.getLogger("vetorml.pipeline")


class PermanentError(Exception):
    """Falha que não melhora com nova tentativa (documento inválido, grande demais, sem texto)."""


# ---------------------------------------------------------------- extração isolada

def _extract_child(conn: PipeConnection, fmt: str, data: bytes, memory_mb: int, cpu_s: int) -> None:
    resource.setrlimit(resource.RLIMIT_AS, (memory_mb * 1024 * 1024, memory_mb * 1024 * 1024))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s + 2))
    try:
        out = extract(DocFormat(fmt), data)
        conn.send(("ok", out.title, [(s.text, s.headings, s.page) for s in out.segments]))
    except FormatError as exc:
        conn.send(("invalid", str(exc), None))
    except MemoryError:
        conn.send(("invalid", "Documento excede o limite de memória da extração.", None))
    except Exception as exc:  # noqa: BLE001 - qualquer falha do parser é do documento
        conn.send(("invalid", f"Falha ao ler o documento ({type(exc).__name__}).", None))
    finally:
        conn.close()


def extract_isolated(fmt: str, data: bytes, timeout_s: int, memory_mb: int) -> Extracted:
    """Roda o parser em processo 'spawn' com limite de memória (RLIMIT_AS), CPU e tempo de parede."""
    ctx = mp.get_context("spawn")
    parent, child = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_extract_child, args=(child, fmt, data, memory_mb, timeout_s), daemon=True)
    proc.start()
    child.close()
    try:
        if not parent.poll(timeout_s):
            raise PermanentError("Tempo limite de extração excedido.")
        status, a, b = parent.recv()
    except EOFError as exc:
        raise PermanentError("Extração interrompida (limite de recursos).") from exc
    finally:
        if proc.is_alive():
            proc.kill()
        proc.join(5)
        parent.close()
    if status != "ok":
        raise PermanentError(str(a))
    return Extracted(segments=[Segment(text=t, headings=tuple(h), page=p) for t, h, p in b], title=a)


# ---------------------------------------------------------------- processamento

@dataclass(slots=True)
class VersionResult:
    version_id: int
    chunks: int
    extracted_chars: int
    extract_ms: float
    embed_ms: float
    activated: bool


def _vector_literal(values: object) -> str:
    return "[" + ",".join(f"{float(x):.7g}" for x in values) + "]"  # type: ignore[attr-defined]


def process_version(session: Session, settings: Settings, provider: EmbeddingProvider, model: EmbeddingModel,
                    version_id: int) -> VersionResult:
    version = session.get(KnowledgeDocumentVersion, version_id)
    if version is None:
        raise PermanentError("Versão inexistente.")
    doc = session.get(KnowledgeDocument, version.document_id)
    assert doc is not None
    data = version.content
    fmt = version.format
    version.status = "processing"
    if doc.deleted_at is None and doc.current_version_id is None:
        doc.status = "processing"
    session.commit()

    t0 = time.perf_counter()
    extracted = extract_isolated(fmt, data, settings.extract_timeout_s, settings.extract_memory_mb)
    chunks = chunk_segments(extracted.segments)
    extract_ms = (time.perf_counter() - t0) * 1000
    if not chunks:
        raise PermanentError("Nenhum fragmento gerado.")
    if len(chunks) > settings.max_chunks_per_document:
        raise PermanentError(f"Documento gera mais de {settings.max_chunks_per_document} fragmentos.")

    # Sem título informado no envio, o documento nasce com o nome do arquivo: o título extraído é melhor.
    use_extracted = bool(extracted.title) and doc.title == (version.filename or "Documento sem título")
    title = extracted.title[:300] if use_extracted and extracted.title else doc.title
    contexts = [" — ".join(x for x in (title, c.section) if x) or None for c in chunks]
    t0 = time.perf_counter()
    vectors = provider.embed_passages([embedding_text(title, c.section, c.content) for c in chunks])
    embed_ms = (time.perf_counter() - t0) * 1000

    rows = [
        {"kb": version.knowledge_base_id, "doc": doc.id, "ver": version.id, "ord": c.ordinal, "section": c.section,
         "page": c.page, "context": ctx, "content": c.content, "words": c.word_count,
         "tokens": provider.token_count(embedding_text(title, c.section, c.content)),  # type: ignore[attr-defined]
         "model": model.id, "emb": _vector_literal(vec)}
        for c, ctx, vec in zip(chunks, contexts, vectors, strict=True)
    ]

    # Transação única: troca os fragmentos e ativa a versão de uma vez.
    session.refresh(doc, with_for_update=True)
    if use_extracted and doc.title == (version.filename or "Documento sem título"):
        doc.title = title
    session.execute(text("DELETE FROM vetorml.knowledge_chunks WHERE document_version_id = :v"), {"v": version.id})
    session.execute(
        text(
            "INSERT INTO vetorml.knowledge_chunks (knowledge_base_id, document_id, document_version_id, ordinal, "
            "section, page, context, content, word_count, token_count, embedding_model_id, embedding) VALUES "
            "(:kb, :doc, :ver, :ord, :section, :page, :context, :content, :words, :tokens, :model, "
            "CAST(:emb AS public.vector))"
        ),
        rows,
    )
    version.status = "ready"
    version.error = None
    version.chunk_count = len(rows)
    version.extracted_chars = extracted.chars
    version.embedding_model_id = model.id
    version.processed_at = func.now()  # type: ignore[assignment]

    activated = False
    newest_ready = session.scalar(
        select(KnowledgeDocumentVersion.version).where(
            KnowledgeDocumentVersion.document_id == doc.id, KnowledgeDocumentVersion.status == "ready",
            KnowledgeDocumentVersion.id != version.id)
        .order_by(KnowledgeDocumentVersion.version.desc()).limit(1)
    )
    is_newest = newest_ready is None or version.version >= newest_ready
    if doc.deleted_at is None and is_newest:
        # Versões anteriores ficam registradas (conteúdo original preservado), mas seus fragmentos saem da busca.
        session.execute(
            text("UPDATE vetorml.knowledge_document_versions SET status = 'superseded' "
                 "WHERE document_id = :d AND id <> :v AND (status = 'ready' OR "
                 "(status IN ('pending','processing','failed') AND version < :n))"),
            {"d": doc.id, "v": version.id, "n": version.version})
        session.execute(
            text("DELETE FROM vetorml.knowledge_chunks WHERE document_id = :d AND document_version_id <> :v"),
            {"d": doc.id, "v": version.id})
        doc.current_version_id = version.id
        doc.status = "ready"
        doc.updated_at = func.now()  # type: ignore[assignment]
        activated = True
    elif not is_newest:
        version.status = "superseded"
        session.execute(text("DELETE FROM vetorml.knowledge_chunks WHERE document_version_id = :v"), {"v": version.id})
    return VersionResult(version.id, len(rows), extracted.chars, round(extract_ms, 1), round(embed_ms, 1), activated)


def next_pending_version(session: Session, document_id: int) -> int | None:
    return session.scalar(
        select(KnowledgeDocumentVersion.id).where(
            KnowledgeDocumentVersion.document_id == document_id,
            KnowledgeDocumentVersion.status.in_(("pending", "processing")))
        .order_by(KnowledgeDocumentVersion.version.desc()).limit(1)
    )


def mark_version_failed(session: Session, version_id: int, message: str) -> None:
    version = session.get(KnowledgeDocumentVersion, version_id)
    if version is None:
        return
    version.status = "failed"
    version.error = message[:500]
    version.processed_at = func.now()  # type: ignore[assignment]
    doc = session.get(KnowledgeDocument, version.document_id)
    if doc is not None and doc.deleted_at is None and doc.current_version_id is None:
        doc.status = "failed"
    elif doc is not None and doc.deleted_at is None:
        doc.status = "ready"  # continua servindo a versão anterior
