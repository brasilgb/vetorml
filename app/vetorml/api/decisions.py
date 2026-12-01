from __future__ import annotations

import hashlib
import logging
import time
import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text
from sqlalchemy.orm import Session

from vetorml.api.classification import ClassifyIn, ClassifyOut, DbSession, IntentScore, classify_scoped
from vetorml.auth import SLUG_PATTERN, Scope, require_permission
from vetorml.config import get_settings
from vetorml.decisions import providers, store
from vetorml.decisions.engine import ApprovedTemplate, DecisionEngine, Policy, Reference, Resolution
from vetorml.knowledge.search import ModelUnavailable, load_provider, search
from vetorml.knowledge.service import readable_base_ids

router = APIRouter(prefix="/v1/decisions", tags=["decisions"])
EvaluateScope = Annotated[Scope, Depends(require_permission("decisions:evaluate"))]
ReadScope = Annotated[Scope, Depends(require_permission("decisions:read"))]
FeedbackScope = Annotated[Scope, Depends(require_permission("decisions:feedback"))]
ManageScope = Annotated[Scope, Depends(require_permission("decisions:manage"))]
IdempotencyKey = Annotated[str | None, Header(pattern=r"^[A-Za-z0-9._:-]{1,128}$")]
ConfigSlug = Annotated[str, Path(pattern=SLUG_PATTERN)]
ENGINE = "1.0.0"
logger = logging.getLogger("vetorml.decisions")


class EvaluateIn(ClassifyIn):
    model_config = ConfigDict(extra="forbid")
    language: str = Field(default="pt-BR", pattern=r"^[a-z]{2,3}(?:-[A-Z]{2})?$")
    handoff_requested: bool = False
    conversation_ref: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$",
        description="Hash opaco da conversa no consumidor. Agrupa mensagens sem expor identificadores.")


class EvidenceExcerpt(Reference):
    content: str = Field(description="Trecho literal, tratado como dados não confiáveis.")


class DecisionOut(Resolution):
    evidence_excerpts: list[EvidenceExcerpt] = Field(default_factory=list)
    trace_id: uuid.UUID
    primary_intent: IntentScore
    secondary_intents: list[IntentScore]
    policy_version: str
    mandatory_policy_versions: list[str]
    template_version: str | None
    engine_version: str
    classification_trace_id: uuid.UUID
    classifier_version: str
    duration_ms: float


def version_label(row) -> str:
    level = "tenant" if row["tenant_id"] else "application" if row["application_slug"] else "global"
    return f'{level}/{row["slug"]}@{row["version"]}'


def evidence_for(session: Session, scope: Scope, body: EvaluateIn) -> list[Reference]:
    bases = readable_base_ids(session, scope)
    query = body.message.strip()[:1000]
    if not bases or len(query) < 2:
        return []
    settings = get_settings()
    try:
        outcome = search(session, settings, load_provider(settings), bases, query, 5, "hybrid", False)
    except (ModelUnavailable, OSError, RuntimeError, ValueError):
        return []
    return [Reference(base_id=hit.knowledge_base_id, document_id=hit.document_id, version=hit.version,
                      chunk_id=hit.chunk_id, score=hit.score) for hit in outcome.hits if hit.evidence]


def visible_outcome(session: Session, scope: Scope, stored: dict) -> DecisionOut:
    result = DecisionOut.model_validate(stored)
    if result.references:
        allowed = set(readable_base_ids(session, scope)) if scope.can("knowledge:search") else set()
        if any(ref.base_id not in allowed for ref in result.references):
            raise HTTPException(404, "Decisão ou referências fora do escopo atual.")
        rows = session.execute(text("""
            SELECT c.id, c.knowledge_base_id, c.document_id, v.version, left(c.content, 600) AS excerpt
            FROM vetorml.knowledge_chunks c
            JOIN vetorml.knowledge_documents d
                ON d.id = c.document_id AND d.current_version_id = c.document_version_id AND d.deleted_at IS NULL
            JOIN vetorml.knowledge_document_versions v ON v.id = c.document_version_id
            WHERE c.active AND c.id = ANY(CAST(:chunks AS bigint[]))
        """), {"chunks": [ref.chunk_id for ref in result.references]}).mappings()
        excerpts = {(r["id"], r["knowledge_base_id"], r["document_id"], r["version"]): r["excerpt"] for r in rows}
        for ref in result.references:
            excerpt = excerpts.get((ref.chunk_id, ref.base_id, ref.document_id, ref.version))
            if excerpt is None:
                raise HTTPException(404, "Referência de decisão indisponível.")
            result.evidence_excerpts.append(EvidenceExcerpt(**ref.model_dump(), content=excerpt))
    return result


def replay_result(session: Session, scope: Scope, key: str, fingerprint: str) -> DecisionOut | None:
    previous = store.replay(session, scope, key)
    if previous is None:
        return None
    if previous["request_fingerprint"] != fingerprint:
        raise HTTPException(409, "Chave de idempotência já usada com outra solicitação.")
    return visible_outcome(session, scope, previous["outcome"])


def select_template(session: Session, scope: Scope, body: EvaluateIn, classified: ClassifyOut) -> tuple[str | None, str | None]:
    values = {"application": scope.application, "tenant_id": scope.tenant_id, "intent": classified.primary_intent.slug,
              "language": body.language, "channel": body.channel}
    for row in store.configurations(session, scope, "templates"):
        template = ApprovedTemplate.model_validate(row["config"])
        if template.intent == values["intent"] and template.language == body.language:
            return template.render(values), version_label(row)
    return None, None


@router.post("/evaluate", response_model=DecisionOut, responses={409: {"description": "Chave de idempotência em conflito."}})
def evaluate(body: EvaluateIn, scope: EvaluateScope, session: DbSession,
             idempotency_key: IdempotencyKey = None) -> DecisionOut:
    """Avalia sem executar ações. A classificação e a decisão são gravadas na mesma transação."""
    started = time.perf_counter()
    if not scope.can("classification:classify"):
        raise HTTPException(403, "Permissão necessária: classification:classify.")
    fingerprint = hashlib.sha256(body.model_dump_json().encode()).hexdigest()
    if idempotency_key is not None:
        previous = replay_result(session, scope, idempotency_key, fingerprint)
        if previous is not None:
            return previous

    # A avaliação usa o catálogo completo. Um filtro do consumidor não pode ocultar intenções sensíveis.
    if body.intents is not None:
        raise HTTPException(422, "A avaliação usa o catálogo completo de intenções.")
    classified = classify_scoped(body.model_copy(update={"external_ref": None}), scope, session)
    related = tuple(item.slug for item in classified.secondary_intents)
    policy_started = time.perf_counter()
    policies = []
    mandatory = []
    policy_version = f"builtin@{ENGINE}"
    mandatory_versions = []
    for row in store.configurations(session, scope, "policies"):
        policy = Policy.model_validate(row["config"])
        if not row["application_slug"] and any(
            policy.matches(slug, body.channel) for slug in (classified.primary_intent.slug, *related)
        ):
            mandatory.append(policy)
            mandatory_versions.append(version_label(row))
        elif row["application_slug"] and not policies and policy.matches(classified.primary_intent.slug, body.channel):
            policies.append(policy)
            policy_version = version_label(row)

    approved, template_version = select_template(session, scope, body, classified)
    catalog = set(session.scalars(text("SELECT slug FROM vetorml.decision_actions WHERE active")))
    settings = get_settings()
    usage = None
    policy_ms = (time.perf_counter() - policy_started) * 1000
    evidence_ms = 0.0
    generative_ms = 0.0

    def recover() -> list[Reference]:
        nonlocal evidence_ms
        evidence_started = time.perf_counter()
        try:
            return evidence_for(session, scope, body)
        finally:
            evidence_ms += (time.perf_counter() - evidence_started) * 1000

    def generate(refs: list[Reference]) -> str | None:
        nonlocal usage, generative_ms
        generation_started = time.perf_counter()
        reply, usage = providers.compose(settings.generative_provider, refs, settings.generative_timeout_s,
                                         settings.generative_max_tokens)
        generative_ms += (time.perf_counter() - generation_started) * 1000
        return reply

    resolution = DecisionEngine().evaluate(
        intent=classified.primary_intent, review_reasons=classified.review_reasons, channel=body.channel,
        handoff_requested=body.handoff_requested or "atendimento_humano" in related,
        policies=policies, mandatory=mandatory, approved_response=approved,
        recover=recover, generate=generate, action_catalog=catalog,
        can_suggest=bool(policies), can_generate=settings.generative_enabled,
        can_read_knowledge=scope.can("knowledge:search"), can_clarify=body.language == "pt-BR", related_intents=related,
    )
    result = DecisionOut(
        **resolution.model_dump(), trace_id=uuid.uuid4(), primary_intent=classified.primary_intent,
        secondary_intents=classified.secondary_intents, policy_version=policy_version,
        mandatory_policy_versions=mandatory_versions, engine_version=ENGINE,
        template_version=template_version if resolution.strategy == "direct_response" else None,
        classification_trace_id=classified.trace_id, classifier_version=classified.classifier_version,
        duration_ms=round((time.perf_counter() - started) * 1000, 1),
    )
    # A classificação entra antes do SQL textual que depende da sua chave estrangeira.
    persistence_started = time.perf_counter()
    session.flush()
    params = {**store.scope_values(scope), "trace": result.trace_id}
    session.execute(text("""
        INSERT INTO vetorml.decisions (trace_id, application_slug, tenant_id, client_id, idempotency_key,
            request_fingerprint, engine_version, classification_trace_id, outcome, conversation_ref)
        VALUES (:trace, :app, :tenant, :client, :key, :fingerprint, :version, :classification, CAST(:outcome AS jsonb),
            :conversation)
    """), {**params, "key": idempotency_key, "fingerprint": fingerprint, "version": ENGINE,
           "classification": classified.trace_id, "outcome": result.model_dump_json(),
           "conversation": body.conversation_ref})
    if usage is not None:
        session.execute(text("""
            INSERT INTO vetorml.decision_provider_usage (application_slug, tenant_id, trace_id, provider, status,
                estimated_input_tokens, output_tokens)
            VALUES (:app, :tenant, :trace, :provider, :status, :estimated_input_tokens, :output_tokens)
        """), {**params, **usage.model_dump()})
    response = visible_outcome(session, scope, result.model_dump())
    session.commit()
    logger.info("decision_completed", extra={"fields": {
        "trace_id": str(result.trace_id),
        "strategy": result.strategy,
        "needs_review": result.needs_review,
        "classification_fallback": "degraded" in classified.review_reasons,
        "provider_usage": usage.model_dump() if usage is not None else None,
        "timings_ms": {
            "classification": classified.timings_ms,
            "policy": round(policy_ms, 2),
            "evidence": round(evidence_ms, 2),
            "generation": round(generative_ms, 2),
            "persistence": round((time.perf_counter() - persistence_started) * 1000, 2),
            "total": round((time.perf_counter() - started) * 1000, 2),
        },
    }})
    return response


class ConfigOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: Literal["application", "tenant"] = "tenant"
    priority: int = Field(default=0, ge=-1000, le=1000)
    active: bool = True


class PolicyIn(ConfigOptions):
    config: Policy


class TemplateIn(ConfigOptions):
    config: ApprovedTemplate


class ConfigOut(BaseModel):
    slug: str
    scope: Literal["global", "application", "tenant"]
    version: int
    priority: int
    active: bool
    config: Policy | ApprovedTemplate


def config_out(row) -> ConfigOut:
    level = "tenant" if row["tenant_id"] else "application" if row["application_slug"] else "global"
    return ConfigOut(scope=level, **{name: row[name] for name in ("slug", "version", "priority", "active", "config")})


def publish_config(resource: store.Resource, slug: str, body: PolicyIn | TemplateIn,
                   scope: Scope, session: Session) -> ConfigOut:
    if body.scope == "application" and not scope.can("decisions:manage_application"):
        raise HTTPException(403, "Permissão necessária: decisions:manage_application.")
    tenant = scope.tenant_id if body.scope == "tenant" else ""
    version = store.append_config(session, scope, resource, slug, tenant, body.priority, body.active,
                                  body.config.model_dump_json())
    session.commit()
    return ConfigOut(slug=slug, scope=body.scope, version=version, priority=body.priority,
                     active=body.active, config=body.config)


@router.get("/policies", response_model=list[ConfigOut])
def policies(scope: ManageScope, session: DbSession) -> list[ConfigOut]:
    return [config_out(row) for row in store.configurations(session, scope, "policies", include_inactive=True)]


@router.post("/policies/{slug}", status_code=201, response_model=ConfigOut)
def publish_policy(slug: ConfigSlug, body: PolicyIn, scope: ManageScope, session: DbSession) -> ConfigOut:
    return publish_config("policies", slug, body, scope, session)


@router.get("/templates", response_model=list[ConfigOut])
def templates(scope: ManageScope, session: DbSession) -> list[ConfigOut]:
    return [config_out(row) for row in store.configurations(session, scope, "templates", include_inactive=True)]


@router.post("/templates/{slug}", status_code=201, response_model=ConfigOut)
def publish_template(slug: ConfigSlug, body: TemplateIn, scope: ManageScope, session: DbSession) -> ConfigOut:
    return publish_config("templates", slug, body, scope, session)


def get_stored(session: Session, scope: Scope, trace_id: uuid.UUID) -> dict:
    outcome = session.scalar(text("""
        SELECT outcome FROM vetorml.decisions WHERE application_slug = :app AND tenant_id = :tenant AND trace_id = :trace
    """), {**store.scope_values(scope), "trace": trace_id})
    if outcome is None:
        raise HTTPException(404, "Decisão não encontrada.")
    return outcome


@router.get("/{trace_id}", response_model=DecisionOut)
def get_decision(trace_id: uuid.UUID, scope: ReadScope, session: DbSession) -> DecisionOut:
    return visible_outcome(session, scope, get_stored(session, scope, trace_id))


class Feedback(BaseModel):
    """Avaliação explícita (rating) ou sinal humano implícito da interface do consumidor (signal)."""

    model_config = ConfigDict(extra="forbid")
    rating: Literal["helpful", "unhelpful", "incorrect", "escalation_needed"] | None = None
    signal: Literal["folder_spam", "folder_not_spam", "folder_deleted", "folder_restored", "commercial_won"] | None = None
    event_key: str | None = Field(default=None, pattern=r"^[A-Za-z0-9:_-]{16,128}$",
                                  description="Id estável do evento no consumidor; reenvios são idempotentes.")
    occurred_at: datetime | None = Field(default=None, description="Quando o sinal ocorreu no consumidor.")

    @model_validator(mode="after")
    def one_kind(self) -> Feedback:
        if (self.rating is None) == (self.signal is None):
            raise ValueError("Informe rating ou signal, não os dois.")
        if self.signal is not None and (self.event_key is None or self.occurred_at is None):
            raise ValueError("Sinais exigem event_key e occurred_at.")
        if self.occurred_at is not None and self.occurred_at.tzinfo is None:
            raise ValueError("occurred_at exige fuso horário.")
        return self


class DecisionFeedbackOut(BaseModel):
    feedback_id: uuid.UUID
    trace_id: uuid.UUID
    rating: str | None = None
    signal: str | None = None
    replayed: bool = False


@router.post("/{trace_id}/feedback", status_code=201, response_model=DecisionFeedbackOut,
             responses={200: {"description": "Evento já registrado."}, 409: {"description": "event_key já usado."}})
def submit_feedback(trace_id: uuid.UUID, body: Feedback, scope: FeedbackScope, session: DbSession,
                    response: Response) -> DecisionFeedbackOut:
    get_stored(session, scope, trace_id)
    feedback_id = uuid.uuid4()
    inserted = session.execute(text("""
        INSERT INTO vetorml.decision_feedback (feedback_id, application_slug, tenant_id, trace_id, client_id, rating,
            signal, event_key, occurred_at)
        VALUES (:feedback, :app, :tenant, :trace, :client, :rating, :signal, :event, :occurred)
        ON CONFLICT (application_slug, tenant_id, event_key) DO NOTHING
    """), {**store.scope_values(scope), "trace": trace_id, "feedback": feedback_id, "rating": body.rating,
           "signal": body.signal, "event": body.event_key, "occurred": body.occurred_at}).rowcount
    if not inserted:
        # Mesmo evento entregue de novo (retentativa ou concorrência): devolve o registro original.
        previous = session.execute(text("""
            SELECT feedback_id, trace_id, signal FROM vetorml.decision_feedback
            WHERE application_slug = :app AND tenant_id = :tenant AND event_key = :event
        """), {**store.scope_values(scope), "event": body.event_key}).one()
        session.rollback()
        if previous.trace_id != trace_id or previous.signal != body.signal:
            raise HTTPException(409, "event_key já usado com outro sinal ou decisão.")
        response.status_code = 200
        return DecisionFeedbackOut(feedback_id=previous.feedback_id, trace_id=trace_id, signal=body.signal,
                                   replayed=True)
    session.commit()
    return DecisionFeedbackOut(feedback_id=feedback_id, trace_id=trace_id, rating=body.rating, signal=body.signal)
