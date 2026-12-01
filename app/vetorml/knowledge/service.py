"""Regras de acesso e operações de escrita da base de conhecimento (usadas pela API e pela CLI).

Modelo de acesso:
- base de tenant: pertence a (aplicação, tenant). Lê quem tem knowledge:read nesse tenant; escreve com knowledge:write.
- base de aplicação: pertence à aplicação. Escrita exige knowledge:manage. Leitura/busca só com concessão explícita
  (knowledge_base_grants) para a aplicação (todos os tenants) ou para um tenant específico.
- base global: criada e alimentada só pela CLI de administração. Leitura/busca só com concessão explícita.
Documentos privados de um tenant nunca são visíveis para outro tenant ou outra aplicação.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from vetorml.auth import Scope
from vetorml.models import (
    EmbeddingModel,
    KnowledgeAuditLog,
    KnowledgeBase,
    KnowledgeBaseGrant,
    KnowledgeDocument,
    KnowledgeDocumentVersion,
    KnowledgeIngestionJob,
)

NOT_FOUND = "Recurso não encontrado."


def _not_found() -> HTTPException:
    # 404 também para o que existe mas pertence a outro escopo: não revela existência.
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)


def granted_condition(application: str, tenant_id: str):  # noqa: ANN201 - expressão SQLAlchemy
    return KnowledgeBase.id.in_(
        select(KnowledgeBaseGrant.knowledge_base_id).where(
            KnowledgeBaseGrant.application_slug == application,
            or_(KnowledgeBaseGrant.tenant_id.is_(None), KnowledgeBaseGrant.tenant_id == tenant_id),
        )
    )


def owned_condition(application: str, tenant_id: str):  # noqa: ANN201
    return and_(
        KnowledgeBase.application_slug == application,
        or_(KnowledgeBase.scope == "application",
            and_(KnowledgeBase.scope == "tenant", KnowledgeBase.tenant_id == tenant_id)),
    )


def readable_condition(application: str, tenant_id: str):  # noqa: ANN201
    """Bases pesquisáveis: as do próprio tenant + as concedidas explicitamente."""
    own_tenant = and_(KnowledgeBase.scope == "tenant", KnowledgeBase.application_slug == application,
                      KnowledgeBase.tenant_id == tenant_id)
    return and_(KnowledgeBase.active.is_(True), or_(own_tenant, granted_condition(application, tenant_id)))


def readable_base_ids(session: Session, scope: Scope) -> list[int]:
    return list(session.scalars(select(KnowledgeBase.id).where(readable_condition(scope.application, scope.tenant_id))))


def visible_bases(session: Session, scope: Scope) -> list[KnowledgeBase]:
    """Para listagem/consulta de metadados: legíveis + as que o escopo administra."""
    cond = or_(readable_condition(scope.application, scope.tenant_id), owned_condition(scope.application, scope.tenant_id))
    return list(session.scalars(select(KnowledgeBase).where(cond).order_by(KnowledgeBase.id)))


def can_write(scope: Scope, base: KnowledgeBase) -> bool:
    if not base.active or base.scope == "global" or base.application_slug != scope.application:
        return False
    if base.scope == "tenant":
        return base.tenant_id == scope.tenant_id and scope.can("knowledge:write")
    return scope.can("knowledge:manage")


def get_visible_base(session: Session, scope: Scope, base_id: int) -> KnowledgeBase:
    base = session.get(KnowledgeBase, base_id)
    if base is None or base.id not in {b.id for b in visible_bases(session, scope)}:
        raise _not_found()
    return base


def get_writable_base(session: Session, scope: Scope, base_id: int) -> KnowledgeBase:
    base = get_visible_base(session, scope, base_id)
    if not can_write(scope, base):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Sem permissão de escrita nesta base.")
    return base


def get_visible_document(session: Session, scope: Scope, doc_id: int) -> tuple[KnowledgeDocument, KnowledgeBase]:
    doc = session.get(KnowledgeDocument, doc_id)
    if doc is None:
        raise _not_found()
    return doc, get_visible_base(session, scope, doc.knowledge_base_id)


def active_model(session: Session) -> EmbeddingModel:
    model = session.scalar(select(EmbeddingModel).where(EmbeddingModel.active.is_(True)))
    if model is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Nenhum modelo de embeddings ativo.")
    return model


def audit(session: Session, actor: str, action: str, object_type: str, object_id: int | None,
          application: str | None, tenant_id: str | None, request_id: str | None = None,
          **details: object) -> None:
    session.add(KnowledgeAuditLog(actor=actor, action=action, object_type=object_type, object_id=object_id,
                                  application_slug=application, tenant_id=tenant_id, request_id=request_id,
                                  details=details))


def enqueue(session: Session, kind: str, doc: KnowledgeDocument, version_id: int | None, requested_by: str,
            max_attempts: int) -> KnowledgeIngestionJob:
    """Enfileira de forma idempotente: se já houver trabalho pendente do mesmo tipo, devolve-o."""
    stmt = (
        pg_insert(KnowledgeIngestionJob)
        .values(kind=kind, knowledge_base_id=doc.knowledge_base_id, document_id=doc.id,
                document_version_id=version_id, requested_by=requested_by, max_attempts=max_attempts)
        .on_conflict_do_nothing(index_elements=["document_id", "kind"],
                                index_where=text("status IN ('queued','running')"))
        .returning(KnowledgeIngestionJob.id)
    )
    job_id = session.scalar(stmt)
    if job_id is None:
        job_id = session.scalar(
            select(KnowledgeIngestionJob.id).where(
                KnowledgeIngestionJob.document_id == doc.id, KnowledgeIngestionJob.kind == kind,
                KnowledgeIngestionJob.status.in_(("queued", "running")))
        )
    job = session.get(KnowledgeIngestionJob, job_id)
    assert job is not None
    return job


class StaleSourceVersion(Exception):
    """Evento da fonte oficial mais antigo (ou conflitante) que o já aplicado a este external_id."""

    def __init__(self, current: int) -> None:
        super().__init__(f"source_version atual: {current}")
        self.current = current


def last_source_version(session: Session, base_id: int, external_id: str) -> int | None:
    """Maior versão de origem já aplicada ao external_id, inclusive em documentos excluídos."""
    return session.scalar(
        select(func.max(KnowledgeDocument.source_version)).where(
            KnowledgeDocument.knowledge_base_id == base_id, KnowledgeDocument.external_id == external_id)
    )


@dataclass(slots=True)
class Upload:
    data: bytes
    fmt: str
    filename: str | None
    title: str | None
    external_id: str | None
    source: str
    source_uri: str | None
    metadata: dict[str, object]
    source_version: int | None = None


@dataclass(slots=True)
class UploadResult:
    document: KnowledgeDocument
    version: KnowledgeDocumentVersion
    job: KnowledgeIngestionJob | None
    deduplicated: bool
    created: bool


def store_upload(session: Session, base: KnowledgeBase, up: Upload, actor: str, max_attempts: int) -> UploadResult:
    """Cria documento ou nova versão. Conteúdo idêntico ao já indexado não gera novo processamento."""
    checksum = hashlib.sha256(up.data).hexdigest()
    doc: KnowledgeDocument | None = None
    if up.external_id:
        doc = session.scalar(
            select(KnowledgeDocument).where(
                KnowledgeDocument.knowledge_base_id == base.id, KnowledgeDocument.external_id == up.external_id,
                KnowledgeDocument.deleted_at.is_(None)).with_for_update()
        )
    else:
        # Sem identificador externo: o mesmo conteúdo na mesma base é o mesmo documento.
        doc = session.scalar(
            select(KnowledgeDocument)
            .join(KnowledgeDocumentVersion, KnowledgeDocumentVersion.document_id == KnowledgeDocument.id)
            .where(KnowledgeDocument.knowledge_base_id == base.id, KnowledgeDocument.deleted_at.is_(None),
                   KnowledgeDocumentVersion.checksum == checksum,
                   KnowledgeDocumentVersion.version == KnowledgeDocument.latest_version)
            .limit(1)
        )

    last_source = (last_source_version(session, base.id, up.external_id)
                   if up.source_version is not None and up.external_id else None)
    if last_source is not None and up.source_version is not None and up.source_version < last_source:
        raise StaleSourceVersion(last_source)

    if doc is not None:
        latest = session.scalar(
            select(KnowledgeDocumentVersion).where(KnowledgeDocumentVersion.document_id == doc.id,
                                                   KnowledgeDocumentVersion.version == doc.latest_version)
        )
        if latest is not None and latest.checksum == checksum and latest.status != "failed":
            if up.source_version is not None and (doc.source_version or 0) < up.source_version:
                doc.source_version = up.source_version  # avança a versão sem reprocessar nada
            if up.metadata and doc.metadata_ != up.metadata:
                doc.metadata_ = up.metadata  # VETORML-13: palavras-chave novas valem sem reprocessar
            return UploadResult(doc, latest, None, deduplicated=True, created=False)
    if last_source is not None and up.source_version == last_source:
        # Mesma versão de origem com conteúdo diferente: conflito, nunca sobrescreve.
        raise StaleSourceVersion(last_source)

    created = doc is None
    if doc is None:
        doc = KnowledgeDocument(knowledge_base_id=base.id, external_id=up.external_id,
                                title=(up.title or up.filename or "Documento sem título")[:300],
                                source=up.source, source_uri=up.source_uri, status="pending", latest_version=0,
                                metadata_=up.metadata, source_version=up.source_version, created_by=actor)
        session.add(doc)
        session.flush()
    else:
        if up.title:
            doc.title = up.title[:300]
        if up.source_uri:
            doc.source_uri = up.source_uri
        if up.metadata:
            doc.metadata_ = up.metadata
        if up.source_version is not None:
            doc.source_version = up.source_version
        doc.status = "pending"
    doc.latest_version += 1
    version = KnowledgeDocumentVersion(document_id=doc.id, knowledge_base_id=base.id, version=doc.latest_version,
                                       checksum=checksum, format=up.fmt, filename=up.filename,
                                       size_bytes=len(up.data), content=up.data, status="pending", created_by=actor)
    session.add(version)
    doc.updated_at = func.now()  # type: ignore[assignment]
    session.flush()
    job = enqueue(session, "ingest", doc, version.id, actor, max_attempts)
    return UploadResult(doc, version, job, deduplicated=False, created=created)
