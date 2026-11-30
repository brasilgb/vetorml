"""Endpoints de classificação de intenções. Todos exigem Bearer + X-Tenant-ID concedido + permissão granular.

Nenhum endpoint exclui mensagens, responde ou executa ações: o resultado é informativo para a aplicação consumidora.
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from vetorml.auth import SLUG_PATTERN, Scope, require_permission
from vetorml.classification import service
from vetorml.classification.catalog import UNKNOWN_SLUG
from vetorml.classification.classifiers import TextEmbedder
from vetorml.classification.engine import classify
from vetorml.classification.supervised import load_verified
from vetorml.classification.text import normalize
from vetorml.config import get_settings
from vetorml.db import get_session
from vetorml.knowledge.search import load_provider
from vetorml.knowledge.service import audit
from vetorml.logging import request_id_var
from vetorml.models import ClassificationFeedback, ClassificationResult, IntentExampleRow, IntentRow, IntentRuleRow

router = APIRouter(prefix="/v1/classification", tags=["classification"])
logger = logging.getLogger("vetorml.classification")

_ERR = {
    401: {"description": "Credencial ausente ou inválida."},
    403: {"description": "Tenant fora da concessão ou permissão ausente."},
    404: {"description": "Não encontrado (ou fora do escopo da credencial)."},
    429: {"description": "Limite de requisições excedido."},
}

ClassifyScope = Annotated[Scope, Depends(require_permission("classification:classify"))]
ReadScope = Annotated[Scope, Depends(require_permission("classification:read"))]
WriteScope = Annotated[Scope, Depends(require_permission("classification:write"))]
FeedbackScope = Annotated[Scope, Depends(require_permission("classification:feedback"))]
DbSession = Annotated[Session, Depends(get_session)]
IdPath = Annotated[int, Path(ge=1, le=2**62)]
CHANNEL_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,31}$"
REF_PATTERN = r"^[\w.:/@#-]{1,200}$"
SCORE_DOC = "Pontuação heurística de 0 a 1 para ordenar e aplicar limiares. Não é probabilidade calibrada."


# ---------------------------------------------------------------- esquemas

class ContextMessage(BaseModel):
    role: Literal["customer", "agent", "system"] = "customer"
    text: str = Field(min_length=1, max_length=1000)


class ClassifyIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    channel: str = Field(default="webchat", pattern=CHANNEL_PATTERN, description="Ex.: webchat, whatsapp, email.")
    context: list[ContextMessage] = Field(default_factory=list, max_length=10,
                                          description="Mensagens anteriores, da mais antiga para a mais recente.")
    intents: list[Annotated[str, Field(pattern=SLUG_PATTERN)]] | None = Field(
        default=None, max_length=50, description="Restringe a classificação a estes slugs.")
    external_ref: str | None = Field(default=None, pattern=REF_PATTERN, description="Id da mensagem no consumidor.")


class IntentScore(BaseModel):
    slug: str
    name: str
    category: str
    score: float = Field(description=SCORE_DOC)


class CandidateOut(BaseModel):
    slug: str
    score: float = Field(description=SCORE_DOC)
    contributions: dict[str, float] = Field(description="Contribuição ponderada de cada método (rules, keywords, "
                                                        "embeddings, supervised, context).")


class ClassifyOut(BaseModel):
    trace_id: uuid.UUID
    primary_intent: IntentScore
    secondary_intents: list[IntentScore]
    category: str
    score: float = Field(description=SCORE_DOC)
    method: str = Field(description="rules | keywords | embeddings | supervised | ensemble | context | none")
    unknown: bool
    needs_review: bool
    review_reasons: list[str] = Field(description="unknown_intent, low_score, ambiguous, sensitive_intent, "
                                                  "context_dependent, classifier_conflict, degraded")
    classifier_version: str
    catalog_revision: str
    candidates: list[CandidateOut]
    timings_ms: dict[str, float]


class KeywordIn(BaseModel):
    pattern: str = Field(min_length=2, max_length=100, description="Palavra ou frase; '*' no fim casa o radical.")
    weight: float = Field(default=0.7, gt=0, le=1)
    negatable: bool = Field(default=False, description="Ignora o termo quando precedido de negação (não, nunca...).")

    @field_validator("pattern")
    @classmethod
    def _normalize(cls, v: str) -> str:
        stem = v.strip().endswith("*")
        body = normalize(v.strip().rstrip("*"))
        if len(body) < 2:
            raise ValueError("palavra-chave muito curta")
        return body + ("*" if stem else "")


class IntentIn(BaseModel):
    slug: str = Field(pattern=SLUG_PATTERN)
    name: str = Field(min_length=1, max_length=120)
    category: str = Field(pattern=SLUG_PATTERN)
    description: str | None = Field(default=None, max_length=1000)
    scope: Literal["tenant", "application"] = Field(
        default="tenant", description="tenant: privada (classification:write). application: da aplicação (manage).")
    priority: int = Field(default=1, ge=0, le=9, description="0 = conversacional (não vence intenção substantiva).")
    review_always: bool = False
    channels: list[Annotated[str, Field(pattern=CHANNEL_PATTERN)]] | None = Field(default=None, min_length=1,
                                                                                   max_length=10)
    keywords: list[KeywordIn] = Field(default_factory=list, max_length=50)
    examples: list[Annotated[str, Field(min_length=2, max_length=500)]] = Field(default_factory=list, max_length=50)


class IntentPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    category: str | None = Field(default=None, pattern=SLUG_PATTERN)
    description: str | None = Field(default=None, max_length=1000)
    priority: int | None = Field(default=None, ge=0, le=9)
    review_always: bool | None = None
    channels: list[Annotated[str, Field(pattern=CHANNEL_PATTERN)]] | None = Field(default=None, min_length=1,
                                                                                   max_length=10)
    active: bool | None = None


class ExampleIn(BaseModel):
    text: str = Field(min_length=2, max_length=500)


class RuleOut(BaseModel):
    id: int
    kind: str
    pattern: str
    weight: float
    negatable: bool
    channels: list[str] | None


class ExampleOut(BaseModel):
    id: int
    text: str
    source: str


class IntentOut(BaseModel):
    id: int
    slug: str
    name: str
    category: str
    description: str | None
    scope: str
    application: str | None
    tenant_id: str | None
    priority: int
    review_always: bool
    channels: list[str] | None
    active: bool
    writable: bool
    created_at: datetime
    updated_at: datetime
    rules: list[RuleOut] | None = None
    examples: list[ExampleOut] | None = None


class FeedbackIn(BaseModel):
    trace_id: uuid.UUID
    decision_trace_id: uuid.UUID | None = None
    is_correct: bool
    correct_intents: list[Annotated[str, Field(pattern=SLUG_PATTERN)]] = Field(default_factory=list, max_length=5)
    comment: str | None = Field(default=None, max_length=500)
    expected_outcome: str | None = Field(default=None, max_length=500)
    message_text: str | None = Field(
        default=None, max_length=2000,
        description="Opcional (opt-in): texto para curadoria futura. Envie só se a política de dados permitir.")


class FeedbackOut(BaseModel):
    id: int
    trace_id: uuid.UUID
    status: str
    created_at: datetime


class ResultOut(BaseModel):
    trace_id: uuid.UUID
    channel: str
    external_ref: str | None
    primary_intent: str
    category: str
    score: float = Field(description=SCORE_DOC)
    secondary: list[dict[str, object]]
    method: str
    unknown: bool
    needs_review: bool
    review_reasons: list[str]
    degraded: bool
    classifier_version_id: int
    supervised_version: str | None
    catalog_revision: str
    message_chars: int
    created_at: datetime


# ---------------------------------------------------------------- conversões

def _intent_out(row: IntentRow, scope: Scope, rules: list[IntentRuleRow] | None = None,
                examples: list[IntentExampleRow] | None = None) -> IntentOut:
    return IntentOut(
        id=row.id, slug=row.slug, name=row.name, category=row.category, description=row.description, scope=row.scope,
        application=row.application_slug, tenant_id=row.tenant_id, priority=row.priority,
        review_always=row.review_always, channels=row.channels, active=row.active,
        writable=service.can_write(scope, row), created_at=row.created_at, updated_at=row.updated_at,
        rules=None if rules is None else [RuleOut(id=r.id, kind=r.kind, pattern=r.pattern, weight=float(r.weight),
                                                  negatable=r.negatable, channels=r.channels) for r in rules],
        examples=None if examples is None else [ExampleOut(id=e.id, text=e.text, source=e.source) for e in examples],
    )


def _embedder() -> tuple[TextEmbedder | None, bool]:
    """(provedor, esperado). Falha ao carregar o modelo não derruba a classificação: segue só com regras."""
    settings = get_settings()
    if not settings.classify_use_embeddings:
        return None, False
    try:
        return load_provider(settings), True
    except Exception as exc:  # noqa: BLE001
        logger.error("modelo indisponível para classificação", extra={"fields": {"error_type": type(exc).__name__}})
        return None, True


# ---------------------------------------------------------------- classificação

def classify_scoped(body: ClassifyIn, scope: Scope, session: Session) -> ClassifyOut:
    """Classifica no escopo autorizado e registra o resultado na transação do chamador."""
    started = time.perf_counter()
    try:
        version, thresholds, emb_cfg = service.active_version(session, get_settings().classifier_name)
    except service.ClassifierUnavailable as exc:
        logger.error("classificador indisponível", extra={"fields": {"error_type": type(exc).__name__}})
        raise HTTPException(status_code=503, detail="Classificador indisponível.") from exc
    catalog = service.load_catalog(session, scope, body.channel, set(body.intents) if body.intents else None)
    embedder, expected = _embedder()
    settings = get_settings()
    supervised = None
    if settings.supervised_artifact or settings.supervised_sha256:
        try:
            supervised = load_verified(settings.supervised_artifact, settings.supervised_sha256 or "", embedder)
        except (OSError, AttributeError, TypeError, ValueError, KeyError) as exc:
            logger.error("artefato supervisionado indisponível", extra={"fields": {"error_type": type(exc).__name__}})
    enabled = bool(settings.supervised_artifact or settings.supervised_sha256)
    outcome = classify(catalog, body.message, body.channel, [c.text for c in body.context], embedder, thresholds,
                       emb_cfg["low"], emb_cfg["high"], expected, supervised,
                       supervised_unavailable=enabled and supervised is None)
    total_ms = round((time.perf_counter() - started) * 1000, 1)
    row = service.store_result(session, scope, outcome, version, body.message, body.channel, len(body.context),
                               body.external_ref, total_ms)

    d = outcome.decision

    def score_of(slug: str, score: float) -> IntentScore:
        i = catalog.get(slug)
        return IntentScore(slug=slug, name=i.name if i else slug, category=i.category if i else "indefinida",
                           score=score)

    primary = score_of(d.primary, d.primary_score)
    return ClassifyOut(
        trace_id=row.trace_id, primary_intent=primary,
        secondary_intents=[score_of(c.slug, c.score) for c in d.secondary], category=primary.category,
        score=d.primary_score, method=d.method, unknown=d.unknown, needs_review=d.needs_review,
        review_reasons=d.review_reasons, classifier_version=f"{version.name}@{outcome.supervised_version or version.version}",
        catalog_revision=catalog.revision,
        candidates=[CandidateOut(slug=c.slug, score=c.score, contributions=c.contributions) for c in d.candidates],
        timings_ms={**outcome.timings_ms, "total": total_ms},
    )


@router.post("/classify", response_model=ClassifyOut, responses={**_ERR, 503: {"description": "Classificador indisponível."}})
def classify_message(body: ClassifyIn, scope: ClassifyScope, session: DbSession) -> ClassifyOut:
    """Classifica uma mensagem no catálogo efetivo (global + aplicação + tenant). Não executa nenhuma ação."""
    result = classify_scoped(body, scope, session)
    session.commit()
    return result


@router.get("/results/{trace_id}", response_model=ResultOut, responses=_ERR)
def get_result(trace_id: uuid.UUID, scope: ReadScope, session: DbSession) -> ResultOut:
    row = session.scalar(select(ClassificationResult).where(
        ClassificationResult.trace_id == trace_id, ClassificationResult.application_slug == scope.application,
        ClassificationResult.tenant_id == scope.tenant_id))
    if row is None:
        raise service.not_found()
    return ResultOut(trace_id=row.trace_id, channel=row.channel, external_ref=row.external_ref,
                     primary_intent=row.primary_intent, category=row.category, score=row.score,
                     secondary=row.secondary, method=row.method, unknown=row.unknown, needs_review=row.needs_review,
                     review_reasons=row.review_reasons, degraded=row.degraded,
                     classifier_version_id=row.classifier_version_id, supervised_version=row.supervised_version,
                     catalog_revision=row.catalog_revision,
                     message_chars=row.message_chars, created_at=row.created_at)


# ---------------------------------------------------------------- catálogo

@router.get("/intents", response_model=list[IntentOut], responses=_ERR)
def list_intents(scope: ReadScope, session: DbSession,
                 channel: Annotated[str | None, Query(pattern=CHANNEL_PATTERN)] = None,
                 effective: Annotated[bool, Query(description="true: só o catálogo efetivo (precedência aplicada).")] = False,
                 ) -> list[IntentOut]:
    """Intenções visíveis: globais, da aplicação e do tenant. Com effective=true, aplica precedência e canal."""
    rows = service.visible_intents(session, scope)
    if effective:
        catalog = service.load_catalog(session, scope, channel or "webchat")
        ids = {i.id for i in catalog.intents.values()}
        rows = [r for r in rows if r.id in ids]
    elif channel:
        rows = [r for r in rows if r.channels is None or channel in r.channels]
    return [_intent_out(r, scope) for r in rows]


@router.get("/intents/{intent_id}", response_model=IntentOut, responses=_ERR)
def get_intent(intent_id: IdPath, scope: ReadScope, session: DbSession) -> IntentOut:
    row = service.get_visible_intent(session, scope, intent_id)
    rules, examples = service.rules_and_examples(session, [row.id])
    return _intent_out(row, scope, rules.get(row.id, []), examples.get(row.id, []))


@router.post("/intents", status_code=201, response_model=IntentOut,
             responses={**_ERR, 409: {"description": "Slug já existe neste escopo."}})
def create_intent(body: IntentIn, scope: WriteScope, session: DbSession) -> IntentOut:
    """Cria intenção privada do tenant (ou da aplicação, com classification:manage). Pode substituir uma global
    de mesmo slug no catálogo efetivo. Intenções globais só pela migração/CLI."""
    if body.scope == "application" and not scope.can("classification:manage"):
        raise HTTPException(status_code=403, detail="Permissão necessária: classification:manage.")
    if body.slug == UNKNOWN_SLUG:
        raise HTTPException(status_code=422, detail="Slug reservado.")
    actor = scope.principal.client_name
    row = IntentRow(scope=body.scope, application_slug=scope.application,
                    tenant_id=scope.tenant_id if body.scope == "tenant" else None, slug=body.slug, name=body.name,
                    category=body.category, description=body.description, priority=body.priority,
                    review_always=body.review_always, channels=body.channels, created_by=actor)
    session.add(row)
    try:
        session.flush()
        for k in {k.pattern: k for k in body.keywords}.values():
            session.add(IntentRuleRow(intent_id=row.id, kind="keyword", pattern=k.pattern, weight=k.weight,
                                      negatable=k.negatable, created_by=actor))
        for text in dict.fromkeys(e.strip() for e in body.examples):
            session.add(IntentExampleRow(intent_id=row.id, text=text, source="api", created_by=actor))
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Já existe uma intenção com este slug neste escopo.") from exc
    audit(session, actor, "intent.create", "intent", row.id, scope.application, scope.tenant_id, request_id_var.get(),
          scope_kind=body.scope, slug=body.slug, keywords=len(body.keywords), examples=len(body.examples))
    session.commit()
    rules, examples = service.rules_and_examples(session, [row.id])
    return _intent_out(row, scope, rules.get(row.id, []), examples.get(row.id, []))


@router.patch("/intents/{intent_id}", response_model=IntentOut, responses=_ERR)
def update_intent(intent_id: IdPath, body: IntentPatch, scope: WriteScope, session: DbSession) -> IntentOut:
    row = service.get_writable_intent(session, scope, intent_id)
    changes = body.model_dump(exclude_unset=True)
    nulls = sorted(k for k, v in changes.items() if v is None and k not in ("description", "channels"))
    if nulls:
        raise HTTPException(status_code=422, detail=f"Campos não aceitam nulo: {', '.join(nulls)}.")
    for key, value in changes.items():
        setattr(row, key, value)
    service.touch(row)
    audit(session, scope.principal.client_name, "intent.update", "intent", row.id, scope.application, scope.tenant_id,
          request_id_var.get(), fields=sorted(changes))
    session.commit()
    return _intent_out(row, scope)


@router.post("/intents/{intent_id}/examples", status_code=201, response_model=ExampleOut,
             responses={**_ERR, 409: {"description": "Exemplo já existe."}})
def add_example(intent_id: IdPath, body: ExampleIn, scope: WriteScope, session: DbSession) -> ExampleOut:
    row = service.get_writable_intent(session, scope, intent_id)
    ex = IntentExampleRow(intent_id=row.id, text=body.text.strip(), source="api", created_by=scope.principal.client_name)
    session.add(ex)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Exemplo já cadastrado nesta intenção.") from exc
    service.touch(row)
    audit(session, scope.principal.client_name, "intent.example.add", "intent", row.id, scope.application,
          scope.tenant_id, request_id_var.get(), example_id=ex.id)
    session.commit()
    return ExampleOut(id=ex.id, text=ex.text, source=ex.source)


@router.post("/intents/{intent_id}/keywords", status_code=201, response_model=RuleOut,
             responses={**_ERR, 409: {"description": "Palavra-chave já existe."}})
def add_keyword(intent_id: IdPath, body: KeywordIn, scope: WriteScope, session: DbSession) -> RuleOut:
    """Só palavras-chave pela API; expressões regulares ficam restritas à CLI de administração."""
    row = service.get_writable_intent(session, scope, intent_id)
    rule = IntentRuleRow(intent_id=row.id, kind="keyword", pattern=body.pattern, weight=body.weight,
                         negatable=body.negatable, created_by=scope.principal.client_name)
    session.add(rule)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Palavra-chave já cadastrada nesta intenção.") from exc
    service.touch(row)
    audit(session, scope.principal.client_name, "intent.rule.add", "intent", row.id, scope.application,
          scope.tenant_id, request_id_var.get(), rule_id=rule.id)
    session.commit()
    return RuleOut(id=rule.id, kind=rule.kind, pattern=rule.pattern, weight=float(rule.weight),
                   negatable=rule.negatable, channels=rule.channels)


def _deactivate(session: Session, scope: Scope, intent_id: int, model: type[IntentExampleRow] | type[IntentRuleRow],
                item_id: int, action: str) -> None:
    row = service.get_writable_intent(session, scope, intent_id)
    item = session.scalar(select(model).where(model.id == item_id, model.intent_id == row.id))
    if item is None:
        raise service.not_found()
    if item.active:
        item.active = False
        service.touch(row)
        audit(session, scope.principal.client_name, action, "intent", row.id, scope.application, scope.tenant_id,
              request_id_var.get(), item_id=item_id)
        session.commit()


@router.delete("/intents/{intent_id}/examples/{example_id}", status_code=204, responses=_ERR)
def remove_example(intent_id: IdPath, example_id: IdPath, scope: WriteScope, session: DbSession) -> None:
    """Desativa o exemplo (exclusão lógica)."""
    _deactivate(session, scope, intent_id, IntentExampleRow, example_id, "intent.example.remove")


@router.delete("/intents/{intent_id}/rules/{rule_id}", status_code=204, responses=_ERR)
def remove_rule(intent_id: IdPath, rule_id: IdPath, scope: WriteScope, session: DbSession) -> None:
    """Desativa a regra (exclusão lógica)."""
    _deactivate(session, scope, intent_id, IntentRuleRow, rule_id, "intent.rule.remove")


# ---------------------------------------------------------------- feedback

@router.post("/feedback", status_code=201, response_model=FeedbackOut, responses=_ERR)
def add_feedback(body: FeedbackIn, scope: FeedbackScope, session: DbSession) -> FeedbackOut:
    """Registra correção/confirmação para curadoria futura. Nada é retreinado nem alterado automaticamente."""
    result = session.scalar(select(ClassificationResult).where(
        ClassificationResult.trace_id == body.trace_id, ClassificationResult.application_slug == scope.application,
        ClassificationResult.tenant_id == scope.tenant_id))
    if result is None:
        raise service.not_found()
    if body.decision_trace_id is not None:
        if not scope.can("decisions:read"):
            raise HTTPException(status_code=403, detail="Permissão necessária: decisions:read.")
        linked = session.scalar(text("""
            SELECT 1 FROM vetorml.decisions
            WHERE trace_id = :decision AND classification_trace_id = :classification
                AND application_slug = :app AND tenant_id = :tenant
        """), {"decision": body.decision_trace_id, "classification": result.trace_id,
               "app": scope.application, "tenant": scope.tenant_id})
        if linked is None:
            raise service.not_found()
    if not body.is_correct and body.correct_intents:
        known = set(service.load_catalog(session, scope, result.channel).intents)
        unknown = sorted(set(body.correct_intents) - known)
        if unknown:
            raise HTTPException(status_code=422, detail=f"Intenções fora do catálogo: {', '.join(unknown)}.")
    corrected = [] if body.is_correct else list(dict.fromkeys(body.correct_intents))
    fb = ClassificationFeedback(
        result_id=result.id, client_id=scope.principal.client_id, application_slug=scope.application,
        tenant_id=scope.tenant_id, is_correct=body.is_correct, decision_trace_id=body.decision_trace_id,
        correct_intents=corrected, corrected_primary=corrected[0] if corrected else None,
        corrected_secondary=corrected[1:], expected_outcome=body.expected_outcome,
        source="authenticated_api", source_reliability="unverified", comment=body.comment,
        message_text=body.message_text, created_by=scope.principal.client_name)
    session.add(fb)
    session.flush()
    audit(session, scope.principal.client_name, "classification.feedback", "classification_result", result.id,
          scope.application, scope.tenant_id, request_id_var.get(), feedback_id=fb.id, is_correct=body.is_correct,
          has_text=body.message_text is not None)
    session.commit()
    return FeedbackOut(id=fb.id, trace_id=result.trace_id, status=fb.status, created_at=fb.created_at)
