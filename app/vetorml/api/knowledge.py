"""Endpoints da base de conhecimento. Todos exigem Bearer + X-Tenant-ID concedido + permissão granular."""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Path, Query, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from vetorml.auth import SLUG_PATTERN, Scope, require_permission
from vetorml.config import get_settings
from vetorml.db import get_session
from vetorml.knowledge import service
from vetorml.knowledge.formats import FormatError, detect_format, validate
from vetorml.knowledge.search import ModelUnavailable, load_provider, query_hash, search
from vetorml.logging import request_id_var
from vetorml.models import (
    EmbeddingModel,
    KnowledgeBase,
    KnowledgeDocument,
    KnowledgeDocumentVersion,
    KnowledgeIngestionJob,
    KnowledgeSearchLog,
)

router = APIRouter(prefix="/v1/knowledge", tags=["knowledge"])
logger = logging.getLogger("vetorml.knowledge")

_ERR = {
    401: {"description": "Credencial ausente ou inválida."},
    403: {"description": "Tenant fora da concessão ou permissão ausente."},
    404: {"description": "Não encontrado (ou fora do escopo da credencial)."},
    429: {"description": "Limite de requisições excedido."},
}

ReadScope = Annotated[Scope, Depends(require_permission("knowledge:read"))]
WriteScope = Annotated[Scope, Depends(require_permission("knowledge:write"))]
ManageScope = Annotated[Scope, Depends(require_permission("knowledge:manage"))]
SearchScope = Annotated[Scope, Depends(require_permission("knowledge:search"))]
DbSession = Annotated[Session, Depends(get_session)]
IdPath = Annotated[int, Path(ge=1, le=2**62)]


# ---------------------------------------------------------------- esquemas

class BaseIn(BaseModel):
    slug: str = Field(pattern=SLUG_PATTERN)
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    scope: Literal["tenant", "application"] = Field(
        default="tenant", description="tenant: privada do tenant (knowledge:manage). application: da aplicação.")


class BaseOut(BaseModel):
    id: int
    scope: str
    application: str | None
    tenant_id: str | None
    slug: str
    name: str
    description: str | None
    active: bool
    readable: bool
    writable: bool
    created_at: datetime


class VersionOut(BaseModel):
    version: int
    status: str
    checksum: str
    format: str
    filename: str | None
    size_bytes: int
    extracted_chars: int | None
    chunk_count: int | None
    embedding_model_id: int | None
    error: str | None
    created_at: datetime
    processed_at: datetime | None


class DocumentOut(BaseModel):
    id: int
    knowledge_base_id: int
    knowledge_base_scope: str
    application: str | None
    tenant_id: str | None
    external_id: str | None
    title: str
    source: str
    source_uri: str | None
    status: str
    current_version: int | None
    latest_version: int
    checksum: str | None
    source_version: int | None
    metadata: dict[str, object]
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None
    versions: list[VersionOut]


class DocumentSummary(BaseModel):
    """Item da listagem para reconciliação: sem conteúdo, só identificação, hash e estado."""

    id: int
    external_id: str | None
    title: str
    source: str
    status: str
    current_version: int | None
    latest_version: int
    checksum: str | None
    source_version: int | None
    metadata: dict[str, object]
    updated_at: datetime
    deleted_at: datetime | None


class DocumentPage(BaseModel):
    items: list[DocumentSummary]
    next_after_id: int | None


class JobOut(BaseModel):
    id: int
    kind: str
    status: str
    document_id: int
    document_version_id: int | None
    attempts: int
    max_attempts: int
    last_error: str | None
    result: dict[str, object] | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class DocumentAccepted(BaseModel):
    document: DocumentOut
    job: JobOut | None
    deduplicated: bool = Field(description="true: conteúdo idêntico à versão atual; nada foi reprocessado.")


class SearchIn(BaseModel):
    query: str = Field(min_length=2, max_length=1000)
    knowledge_base_ids: list[int] | None = Field(default=None, max_length=50)
    top_k: int = Field(default=5, ge=1, le=20)
    mode: Literal["hybrid", "vector", "text"] = "hybrid"
    include_below_threshold: bool = Field(
        default=False, description="Inclui fragmentos abaixo do limiar de evidência (marcados com evidence=false).")


class SourceOut(BaseModel):
    document_id: int
    title: str
    external_id: str | None
    source: str
    source_uri: str | None
    version: int
    section: str | None
    page: int | None


class ResultOut(BaseModel):
    chunk_id: int
    content: str
    knowledge_base_id: int
    knowledge_base_slug: str
    knowledge_base_scope: str
    source: SourceOut
    score: float = Field(description="Relevância combinada (RRF). Serve para ordenar, não é probabilidade.")
    vector_similarity: float = Field(description="Similaridade de cosseno com a pergunta (-1 a 1). Não é probabilidade.")
    text_rank: float | None
    lexical_coverage: float = Field(
        description="Fração dos termos da pergunta presentes no fragmento (sem os termos genéricos quando "
                    "VETORML_SEARCH_IGNORE_GENERIC_LEXEMES=true).")
    evidence: bool


class ModelOut(BaseModel):
    name: str
    revision: str
    dimension: int


class SearchOut(BaseModel):
    no_evidence: bool = Field(description="true: nenhum fragmento atingiu o limiar de evidência.")
    message: str | None
    results: list[ResultOut]
    mode: str
    knowledge_base_ids: list[int]
    candidates: int
    model: ModelOut
    timings_ms: dict[str, float]


# ---------------------------------------------------------------- conversões

def _base_out(base: KnowledgeBase, scope: Scope, readable_ids: set[int]) -> BaseOut:
    return BaseOut(id=base.id, scope=base.scope, application=base.application_slug, tenant_id=base.tenant_id,
                   slug=base.slug, name=base.name, description=base.description, active=base.active,
                   readable=base.id in readable_ids, writable=service.can_write(scope, base),
                   created_at=base.created_at)


def _doc_out(session: Session, doc: KnowledgeDocument, base: KnowledgeBase) -> DocumentOut:
    versions = list(session.scalars(
        select(KnowledgeDocumentVersion).where(KnowledgeDocumentVersion.document_id == doc.id)
        .order_by(KnowledgeDocumentVersion.version.desc()).limit(20)))
    current = next((v for v in versions if v.id == doc.current_version_id), None)
    latest = versions[0] if versions else None
    return DocumentOut(
        id=doc.id, knowledge_base_id=base.id, knowledge_base_scope=base.scope, application=base.application_slug,
        tenant_id=base.tenant_id, external_id=doc.external_id, title=doc.title, source=doc.source,
        source_uri=doc.source_uri, status=doc.status, current_version=current.version if current else None,
        latest_version=doc.latest_version, checksum=latest.checksum if latest else None,
        source_version=doc.source_version, metadata=doc.metadata_,
        created_at=doc.created_at, updated_at=doc.updated_at, deleted_at=doc.deleted_at,
        versions=[VersionOut(version=v.version, status=v.status, checksum=v.checksum, format=v.format,
                             filename=v.filename, size_bytes=v.size_bytes, extracted_chars=v.extracted_chars,
                             chunk_count=v.chunk_count, embedding_model_id=v.embedding_model_id, error=v.error,
                             created_at=v.created_at, processed_at=v.processed_at) for v in versions],
    )


def _job_out(job: KnowledgeIngestionJob) -> JobOut:
    return JobOut(id=job.id, kind=job.kind, status=job.status, document_id=job.document_id,
                  document_version_id=job.document_version_id, attempts=job.attempts, max_attempts=job.max_attempts,
                  last_error=job.last_error, result=job.result, created_at=job.created_at, started_at=job.started_at,
                  finished_at=job.finished_at)


def _bad_request(msg: str) -> HTTPException:
    return HTTPException(status_code=422, detail=msg)


def _stale(current: int) -> JSONResponse:
    return JSONResponse(status_code=409, content={
        "detail": "source_version anterior à já aplicada a este documento; nada foi alterado.",
        "code": "stale_source_version", "source_version": current})


_STALE = {409: {"description": "source_version anterior à já aplicada (code=stale_source_version)."}}


# ---------------------------------------------------------------- bases

@router.post("/bases", status_code=201, response_model=BaseOut, responses={**_ERR, 409: {"description": "Slug já existe."}})
def create_base(body: BaseIn, scope: ManageScope, session: DbSession) -> BaseOut:
    """Cria base privada do tenant ou da aplicação. Bases globais só pela CLI de administração."""
    base = KnowledgeBase(scope=body.scope, application_slug=scope.application,
                         tenant_id=scope.tenant_id if body.scope == "tenant" else None, slug=body.slug,
                         name=body.name, description=body.description, created_by=scope.principal.client_name)
    session.add(base)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Já existe uma base com este slug neste escopo.") from exc
    service.audit(session, scope.principal.client_name, "base.create", "knowledge_base", base.id, scope.application,
                  scope.tenant_id, request_id_var.get(), scope_kind=body.scope, slug=body.slug)
    session.commit()
    return _base_out(base, scope, set(service.readable_base_ids(session, scope)))


@router.get("/bases", response_model=list[BaseOut], responses=_ERR)
def list_bases(scope: ReadScope, session: DbSession) -> list[BaseOut]:
    """Bases legíveis (do tenant e concedidas) e as que a credencial administra."""
    readable = set(service.readable_base_ids(session, scope))
    return [_base_out(b, scope, readable) for b in service.visible_bases(session, scope)]


# ---------------------------------------------------------------- documentos

@router.post("/documents", status_code=202, response_model=DocumentAccepted,
             responses={**_ERR, **_STALE,
                        200: {"model": DocumentAccepted, "description": "Duplicado: nada reprocessado."},
                        413: {"description": "Arquivo acima do limite."}, 422: {"description": "Arquivo inválido."}})
def upload_document(
    scope: WriteScope,
    session: DbSession,
    file: Annotated[UploadFile, File(description="TXT, Markdown, PDF com texto, HTML, DOCX ou JSON.")],
    knowledge_base_id: Annotated[int, Form(ge=1)],
    title: Annotated[str | None, Form(max_length=300)] = None,
    external_id: Annotated[str | None, Form(max_length=200, pattern=r"^[\w.:/@#-]{1,200}$")] = None,
    source: Annotated[str, Form(max_length=100, pattern=r"^[\w.:-]{1,100}$")] = "upload",
    source_uri: Annotated[str | None, Form(max_length=1000)] = None,
    format: Annotated[str | None, Form(max_length=20)] = None,  # noqa: A002 - nome do campo do contrato
    metadata: Annotated[str | None, Form(max_length=8192, description="Objeto JSON (até 8 KB).")] = None,
    source_version: Annotated[int | None, Form(ge=0, le=2**62, description=(
        "Versão monotônica da fonte oficial (exige external_id). Menor que a já aplicada: 409."))] = None,
) -> DocumentAccepted | JSONResponse:
    """Recebe e valida o documento; o processamento (extração, fragmentos, embeddings) é assíncrono no worker."""
    settings = get_settings()
    data = file.file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail=f"Arquivo acima de {settings.max_upload_bytes} bytes.")
    try:
        fmt = detect_format(file.filename, format)
        validate(fmt, data)
    except FormatError as exc:
        raise _bad_request(str(exc)) from exc
    meta: dict[str, object] = {}
    if metadata:
        try:
            meta = json.loads(metadata)
        except json.JSONDecodeError as exc:
            raise _bad_request("metadata deve ser um objeto JSON.") from exc
        if not isinstance(meta, dict):
            raise _bad_request("metadata deve ser um objeto JSON.")

    if source_version is not None and not external_id:
        raise _bad_request("source_version exige external_id.")

    base = service.get_writable_base(session, scope, knowledge_base_id)
    filename = (file.filename or "").rsplit("/", 1)[-1][:255] or None
    up = service.Upload(data=data, fmt=fmt.value, filename=filename, title=title, external_id=external_id,
                        source=source, source_uri=source_uri, metadata=meta, source_version=source_version)
    try:
        res = service.store_upload(session, base, up, scope.principal.client_name, settings.job_max_attempts)
    except service.StaleSourceVersion as exc:
        session.rollback()
        return _stale(exc.current)
    except IntegrityError as exc:  # corrida entre dois envios do mesmo external_id
        session.rollback()
        raise HTTPException(status_code=409, detail="Envio concorrente do mesmo documento; tente novamente.") from exc
    if not res.deduplicated:
        service.audit(session, scope.principal.client_name, "document.upload", "knowledge_document", res.document.id,
                      scope.application, scope.tenant_id, request_id_var.get(), version=res.version.version,
                      checksum=res.version.checksum, size=len(data), format=fmt.value, created=res.created,
                      source_version=source_version)
    session.commit()
    out = DocumentAccepted(document=_doc_out(session, res.document, base),
                           job=_job_out(res.job) if res.job else None, deduplicated=res.deduplicated)
    if res.deduplicated:
        return JSONResponse(status_code=200, content=out.model_dump(mode="json"))
    return out


@router.get("/documents", response_model=DocumentPage, responses=_ERR)
def list_documents(
    scope: ReadScope,
    session: DbSession,
    knowledge_base_id: Annotated[int, Query(ge=1, le=2**62)],
    external_id_prefix: Annotated[str | None, Query(max_length=200, pattern=r"^[\w.:/@#-]{1,200}$")] = None,
    include_deleted: bool = False,
    after_id: Annotated[int, Query(ge=0, le=2**62)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> DocumentPage:
    """Documentos de uma base visível (reconciliação da fonte oficial). Paginação por id crescente."""
    base = service.get_visible_base(session, scope, knowledge_base_id)
    stmt = (
        select(KnowledgeDocument, KnowledgeDocumentVersion.checksum)
        .outerjoin(KnowledgeDocumentVersion, (KnowledgeDocumentVersion.document_id == KnowledgeDocument.id)
                   & (KnowledgeDocumentVersion.version == KnowledgeDocument.latest_version))
        .where(KnowledgeDocument.knowledge_base_id == base.id, KnowledgeDocument.id > after_id)
        .order_by(KnowledgeDocument.id).limit(limit + 1)
    )
    if not include_deleted:
        stmt = stmt.where(KnowledgeDocument.deleted_at.is_(None))
    if external_id_prefix:
        escaped = external_id_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        stmt = stmt.where(KnowledgeDocument.external_id.like(escaped + "%", escape="\\"))
    rows = session.execute(stmt).all()
    page = rows[:limit]
    current = {v_id: v for v_id, v in session.execute(
        select(KnowledgeDocumentVersion.id, KnowledgeDocumentVersion.version).where(
            KnowledgeDocumentVersion.id.in_([d.current_version_id for d, _ in page if d.current_version_id])))}
    items = [DocumentSummary(
        id=d.id, external_id=d.external_id, title=d.title, source=d.source, status=d.status,
        current_version=current.get(d.current_version_id) if d.current_version_id else None,
        latest_version=d.latest_version, checksum=checksum, source_version=d.source_version, metadata=d.metadata_,
        updated_at=d.updated_at, deleted_at=d.deleted_at) for d, checksum in page]
    return DocumentPage(items=items, next_after_id=page[-1][0].id if len(rows) > limit else None)


@router.get("/documents/{document_id}", response_model=DocumentOut, responses=_ERR)
def get_document(document_id: IdPath, scope: ReadScope, session: DbSession) -> DocumentOut:
    doc, base = service.get_visible_document(session, scope, document_id)
    return _doc_out(session, doc, base)


@router.post("/documents/{document_id}/reindex", status_code=202, response_model=JobOut, responses=_ERR)
def reindex_document(document_id: IdPath, scope: WriteScope, session: DbSession) -> JobOut:
    """Reprocessa a versão atual com o modelo ativo. Idempotente: devolve o trabalho pendente, se houver."""
    doc, base = service.get_visible_document(session, scope, document_id)
    if not service.can_write(scope, base):
        raise HTTPException(status_code=403, detail="Sem permissão de escrita nesta base.")
    if doc.deleted_at is not None:
        raise HTTPException(status_code=409, detail="Documento excluído.")
    job = service.enqueue(session, "reindex", doc, doc.current_version_id, scope.principal.client_name,
                          get_settings().job_max_attempts)
    service.audit(session, scope.principal.client_name, "document.reindex", "knowledge_document", doc.id,
                  scope.application, scope.tenant_id, request_id_var.get(), job_id=job.id)
    session.commit()
    return _job_out(job)


@router.delete("/documents/{document_id}", response_model=DocumentAccepted, responses={**_ERR, **_STALE})
def delete_document(
    document_id: IdPath,
    scope: WriteScope,
    session: DbSession,
    source_version: Annotated[int | None, Query(ge=0, le=2**62, description=(
        "Versão monotônica da fonte oficial. Menor que a já aplicada: 409 e o documento permanece."))] = None,
) -> DocumentAccepted | JSONResponse:
    """Exclusão lógica imediata (sai da busca na hora); os fragmentos são removidos pelo worker."""
    doc, base = service.get_visible_document(session, scope, document_id)
    if not service.can_write(scope, base):
        raise HTTPException(status_code=403, detail="Sem permissão de escrita nesta base.")
    session.refresh(doc, with_for_update=True)
    if source_version is not None and doc.source_version is not None and source_version < doc.source_version:
        session.rollback()
        return _stale(doc.source_version)
    job = None
    if doc.deleted_at is None:
        doc.deleted_at = datetime.now().astimezone()
        doc.status = "deleted"
        if source_version is not None:
            doc.source_version = source_version
        session.flush()
        job = service.enqueue(session, "purge", doc, None, scope.principal.client_name, get_settings().job_max_attempts)
        service.audit(session, scope.principal.client_name, "document.delete", "knowledge_document", doc.id,
                      scope.application, scope.tenant_id, request_id_var.get(), job_id=job.id,
                      source_version=source_version)
        session.commit()
    return DocumentAccepted(document=_doc_out(session, doc, base), job=_job_out(job) if job else None,
                            deduplicated=False)


@router.get("/jobs/{job_id}", response_model=JobOut, responses=_ERR)
def get_job(job_id: IdPath, scope: ReadScope, session: DbSession) -> JobOut:
    job = session.get(KnowledgeIngestionJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=service.NOT_FOUND)
    service.get_visible_base(session, scope, job.knowledge_base_id)
    return _job_out(job)


# ---------------------------------------------------------------- busca

@router.post("/search", response_model=SearchOut, responses={**_ERR, 503: {"description": "Modelo indisponível."}})
def search_knowledge(body: SearchIn, scope: SearchScope, session: DbSession) -> SearchOut:
    """Busca híbrida nas bases do tenant e nas concedidas. Sem evidência suficiente: no_evidence=true."""
    started = time.perf_counter()
    settings = get_settings()
    readable = service.readable_base_ids(session, scope)
    if body.knowledge_base_ids is not None:
        requested = set(body.knowledge_base_ids)
        if not requested <= set(readable):
            raise HTTPException(status_code=404, detail="Base de conhecimento não encontrada.")
        base_ids = sorted(requested)
    else:
        base_ids = readable
    try:
        provider = load_provider(settings)
        outcome = search(session, settings, provider, base_ids, body.query, body.top_k, body.mode,
                         body.include_below_threshold)
    except ModelUnavailable as exc:
        logger.error("modelo de embeddings indisponível", extra={"fields": {"error_type": type(exc).__name__}})
        raise HTTPException(status_code=503, detail="Modelo de embeddings indisponível.") from exc
    total_ms = round((time.perf_counter() - started) * 1000, 1)
    session.add(KnowledgeSearchLog(
        client_id=scope.principal.client_id, application_slug=scope.application, tenant_id=scope.tenant_id,
        query_sha256=query_hash(body.query), query_chars=len(body.query), mode=body.mode, top_k=body.top_k,
        knowledge_base_ids=base_ids, result_count=len(outcome.hits), top_similarity=outcome.top_similarity,
        no_evidence=outcome.no_evidence, duration_ms=total_ms, embedding_model_id=outcome.model.id))
    session.commit()
    model: EmbeddingModel = outcome.model
    return SearchOut(
        no_evidence=outcome.no_evidence,
        message="Não há conhecimento suficientemente relevante para esta pergunta." if outcome.no_evidence else None,
        results=[ResultOut(
            chunk_id=h.chunk_id, content=h.content, knowledge_base_id=h.knowledge_base_id,
            knowledge_base_slug=h.knowledge_base_slug, knowledge_base_scope=h.knowledge_base_scope,
            source=SourceOut(document_id=h.document_id, title=h.document_title, external_id=h.external_id,
                             source=h.source, source_uri=h.source_uri, version=h.version, section=h.section,
                             page=h.page),
            score=h.score, vector_similarity=h.vector_similarity, text_rank=h.text_rank,
            lexical_coverage=h.lexical_coverage, evidence=h.evidence) for h in outcome.hits],
        mode=body.mode, knowledge_base_ids=base_ids, candidates=outcome.candidates,
        model=ModelOut(name=model.name, revision=model.revision, dimension=model.dimension),
        timings_ms={"embedding": outcome.embed_ms, "database": outcome.db_ms, "total": total_ms},
    )
