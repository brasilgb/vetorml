from __future__ import annotations

from datetime import datetime

import uuid

from sqlalchemy import ARRAY, BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, LargeBinary, MetaData, SmallInteger, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

SCHEMA = "vetorml"


class Base(DeclarativeBase):
    metadata = MetaData(schema=SCHEMA)


class Application(Base):
    """Aplicação consumidora (ex.: vetorleads)."""

    __tablename__ = "applications"

    slug: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ApiClient(Base):
    """Credencial de uma aplicação. Só o SHA-256 do token é guardado."""

    __tablename__ = "api_clients"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    application_slug: Mapped[str] = mapped_column(ForeignKey("applications.slug", ondelete="RESTRICT"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    permissions: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}", default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    tenants: Mapped[list[ClientTenantGrant]] = relationship(lazy="selectin", cascade="all, delete-orphan")


class ClientTenantGrant(Base):
    """Tenant que uma credencial pode acessar dentro da sua aplicação."""

    __tablename__ = "client_tenant_grants"

    client_id: Mapped[int] = mapped_column(ForeignKey("api_clients.id", ondelete="CASCADE"), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text, primary_key=True)


# ------------------------------------------------------------------ base de conhecimento (VETORML-02)


class EmbeddingModel(Base):
    __tablename__ = "embedding_models"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text)
    revision: Mapped[str] = mapped_column(Text)
    artifact: Mapped[str] = mapped_column(Text)
    artifact_sha256: Mapped[str] = mapped_column(Text)
    dimension: Mapped[int] = mapped_column(Integer)
    max_tokens: Mapped[int] = mapped_column(Integer)
    license: Mapped[str] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeBase(Base):
    __tablename__ = "knowledge_bases"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    scope: Mapped[str] = mapped_column(Text)  # global | application | tenant
    application_slug: Mapped[str | None] = mapped_column(ForeignKey("applications.slug"))
    tenant_id: Mapped[str | None] = mapped_column(Text)
    slug: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, server_default="true", default=True)
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeBaseGrant(Base):
    """Concessão explícita de leitura de uma base global/de aplicação a uma aplicação (todos os tenants ou um)."""

    __tablename__ = "knowledge_base_grants"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    knowledge_base_id: Mapped[int] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"))
    application_slug: Mapped[str] = mapped_column(ForeignKey("applications.slug", ondelete="CASCADE"))
    tenant_id: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeDocument(Base):
    __tablename__ = "knowledge_documents"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    knowledge_base_id: Mapped[int] = mapped_column(ForeignKey("knowledge_bases.id"))
    external_id: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text)
    source_uri: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="pending")
    current_version_id: Mapped[int | None] = mapped_column(BigInteger)
    latest_version: Mapped[int] = mapped_column(Integer, default=0)
    metadata_: Mapped[dict[str, object]] = mapped_column("metadata", JSONB, default=dict)
    # VETORML-11: versão monotônica da fonte oficial (evento da aplicação); protege contra envios fora de ordem.
    source_version: Mapped[int | None] = mapped_column(BigInteger)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeDocumentVersion(Base):
    __tablename__ = "knowledge_document_versions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("knowledge_documents.id", ondelete="CASCADE"))
    knowledge_base_id: Mapped[int] = mapped_column(BigInteger)
    version: Mapped[int] = mapped_column(Integer)
    checksum: Mapped[str] = mapped_column(Text)
    format: Mapped[str] = mapped_column(Text)
    filename: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(Integer)
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    status: Mapped[str] = mapped_column(Text, default="pending")
    error: Mapped[str | None] = mapped_column(Text)
    extracted_chars: Mapped[int | None] = mapped_column(Integer)
    chunk_count: Mapped[int | None] = mapped_column(Integer)
    embedding_model_id: Mapped[int | None] = mapped_column(SmallInteger)
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class KnowledgeIngestionJob(Base):
    __tablename__ = "knowledge_ingestion_jobs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(Text)  # ingest | reindex | purge
    knowledge_base_id: Mapped[int] = mapped_column(BigInteger)
    document_id: Mapped[int] = mapped_column(ForeignKey("knowledge_documents.id", ondelete="CASCADE"))
    document_version_id: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(Text, default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    locked_by: Mapped[str | None] = mapped_column(Text)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    requested_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class KnowledgeSearchLog(Base):
    """Métricas de busca. Guarda o hash da pergunta, nunca o texto."""

    __tablename__ = "knowledge_search_logs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    client_id: Mapped[int] = mapped_column(BigInteger)
    application_slug: Mapped[str] = mapped_column(Text)
    tenant_id: Mapped[str] = mapped_column(Text)
    query_sha256: Mapped[str] = mapped_column(Text)
    query_chars: Mapped[int] = mapped_column(Integer)
    mode: Mapped[str] = mapped_column(Text)
    top_k: Mapped[int] = mapped_column(Integer)
    knowledge_base_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger))
    result_count: Mapped[int] = mapped_column(Integer)
    top_similarity: Mapped[float | None]
    no_evidence: Mapped[bool] = mapped_column(Boolean)
    duration_ms: Mapped[float]
    embedding_model_id: Mapped[int | None] = mapped_column(SmallInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeAuditLog(Base):
    __tablename__ = "knowledge_audit_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    actor: Mapped[str] = mapped_column(Text)
    application_slug: Mapped[str | None] = mapped_column(Text)
    tenant_id: Mapped[str | None] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    object_type: Mapped[str] = mapped_column(Text)
    object_id: Mapped[int | None] = mapped_column(BigInteger)
    details: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    request_id: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ------------------------------------------------------------------ classificação de intenções (VETORML-03)


class ClassifierVersion(Base):
    __tablename__ = "classifier_versions"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    version: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)  # ensemble | supervised
    config: Mapped[dict[str, object]] = mapped_column(JSONB)
    training_data_sha256: Mapped[str | None] = mapped_column(Text)
    metrics: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    active: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class IntentRow(Base):
    __tablename__ = "intents"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    scope: Mapped[str] = mapped_column(Text)  # global | application | tenant
    application_slug: Mapped[str | None] = mapped_column(ForeignKey("applications.slug"))
    tenant_id: Mapped[str | None] = mapped_column(Text)
    slug: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    priority: Mapped[int] = mapped_column(SmallInteger, default=1)
    review_always: Mapped[bool] = mapped_column(Boolean, default=False)
    channels: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class IntentRuleRow(Base):
    __tablename__ = "intent_rules"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    intent_id: Mapped[int] = mapped_column(ForeignKey("intents.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(Text)  # keyword | regex
    pattern: Mapped[str] = mapped_column(Text)
    weight: Mapped[float] = mapped_column(Float)
    negatable: Mapped[bool] = mapped_column(Boolean, default=False)
    channels: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class IntentExampleRow(Base):
    __tablename__ = "intent_examples"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    intent_id: Mapped[int] = mapped_column(ForeignKey("intents.id", ondelete="CASCADE"))
    text: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text, default="api")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ClassificationResult(Base):
    """Resultado de uma classificação. Guarda hash e tamanho da mensagem, nunca o texto."""

    __tablename__ = "classification_results"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    trace_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), unique=True)
    client_id: Mapped[int] = mapped_column(BigInteger)
    application_slug: Mapped[str] = mapped_column(Text)
    tenant_id: Mapped[str] = mapped_column(Text)
    channel: Mapped[str] = mapped_column(Text)
    external_ref: Mapped[str | None] = mapped_column(Text)
    message_sha256: Mapped[str] = mapped_column(Text)
    message_chars: Mapped[int] = mapped_column(Integer)
    context_count: Mapped[int] = mapped_column(SmallInteger, default=0)
    primary_intent: Mapped[str] = mapped_column(Text)
    primary_intent_id: Mapped[int | None] = mapped_column(ForeignKey("intents.id", ondelete="SET NULL"))
    category: Mapped[str] = mapped_column(Text)
    score: Mapped[float] = mapped_column(Float)
    secondary: Mapped[list[dict[str, object]]] = mapped_column(JSONB, default=list)
    candidates: Mapped[list[dict[str, object]]] = mapped_column(JSONB, default=list)
    method: Mapped[str] = mapped_column(Text)
    unknown: Mapped[bool] = mapped_column(Boolean)
    needs_review: Mapped[bool] = mapped_column(Boolean)
    review_reasons: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)
    degraded: Mapped[bool] = mapped_column(Boolean, default=False)
    classifier_version_id: Mapped[int] = mapped_column(ForeignKey("classifier_versions.id"))
    supervised_version: Mapped[str | None] = mapped_column(Text)
    catalog_revision: Mapped[str] = mapped_column(Text)
    duration_ms: Mapped[float] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ClassificationFeedback(Base):
    __tablename__ = "classification_feedback"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    result_id: Mapped[int] = mapped_column(ForeignKey("classification_results.id", ondelete="CASCADE"))
    client_id: Mapped[int] = mapped_column(BigInteger)
    application_slug: Mapped[str] = mapped_column(Text)
    tenant_id: Mapped[str] = mapped_column(Text)
    is_correct: Mapped[bool] = mapped_column(Boolean)
    correct_intents: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)
    decision_trace_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    corrected_primary: Mapped[str | None] = mapped_column(Text)
    corrected_secondary: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)
    expected_outcome: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text)
    source_reliability: Mapped[str] = mapped_column(Text)
    comment: Mapped[str | None] = mapped_column(Text)
    message_text: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="pending")
    reviewed_by: Mapped[str | None] = mapped_column(Text)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
