"""Acesso a banco da classificação: catálogo visível, versão ativa, gestão de intenções e persistência.

Regras de acesso (a autorização principal é aqui; o RLS é a segunda barreira):
- global: leitura por todos; escrita só pela migração/CLI.
- application: leitura pelos tenants da aplicação; escrita com classification:manage.
- tenant: leitura e escrita só pelo próprio tenant (escrita com classification:write).
"""

from __future__ import annotations

import hashlib
import uuid
from collections import defaultdict
from datetime import datetime

from fastapi import HTTPException, status
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from vetorml.auth import Scope
from vetorml.classification.catalog import Catalog, Example, Intent, Rule, resolve
from vetorml.classification.decision import Thresholds
from vetorml.classification.engine import ENGINE_VERSION, Outcome
from vetorml.models import (
    ClassificationResult,
    ClassifierVersion,
    IntentExampleRow,
    IntentRow,
    IntentRuleRow,
)

NOT_FOUND = "Recurso não encontrado."


class ClassifierUnavailable(RuntimeError):
    pass


def not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)


def visible_condition(application: str, tenant_id: str):  # noqa: ANN201 - expressão SQLAlchemy
    return or_(
        IntentRow.scope == "global",
        and_(IntentRow.application_slug == application,
             or_(IntentRow.scope == "application",
                 and_(IntentRow.scope == "tenant", IntentRow.tenant_id == tenant_id))),
    )


def can_write(scope: Scope, intent: IntentRow) -> bool:
    if intent.scope == "global" or intent.application_slug != scope.application:
        return False
    if intent.scope == "tenant":
        return intent.tenant_id == scope.tenant_id and scope.can("classification:write")
    return scope.can("classification:manage")


def visible_intents(session: Session, scope: Scope, include_inactive: bool = True) -> list[IntentRow]:
    q = select(IntentRow).where(visible_condition(scope.application, scope.tenant_id))
    if not include_inactive:
        q = q.where(IntentRow.active.is_(True))
    return list(session.scalars(q.order_by(IntentRow.slug, IntentRow.id)))


def get_visible_intent(session: Session, scope: Scope, intent_id: int) -> IntentRow:
    intent = session.scalar(select(IntentRow).where(IntentRow.id == intent_id,
                                                    visible_condition(scope.application, scope.tenant_id)))
    if intent is None:
        raise not_found()
    return intent


def get_writable_intent(session: Session, scope: Scope, intent_id: int) -> IntentRow:
    intent = get_visible_intent(session, scope, intent_id)
    if not can_write(scope, intent):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Sem permissão de escrita nesta intenção.")
    return intent


def rules_and_examples(session: Session, intent_ids: list[int]) -> tuple[dict[int, list[IntentRuleRow]],
                                                                         dict[int, list[IntentExampleRow]]]:
    rules: dict[int, list[IntentRuleRow]] = defaultdict(list)
    examples: dict[int, list[IntentExampleRow]] = defaultdict(list)
    if not intent_ids:
        return rules, examples
    for r in session.scalars(select(IntentRuleRow).where(IntentRuleRow.intent_id.in_(intent_ids),
                                                         IntentRuleRow.active.is_(True)).order_by(IntentRuleRow.id)):
        rules[r.intent_id].append(r)
    for e in session.scalars(select(IntentExampleRow).where(IntentExampleRow.intent_id.in_(intent_ids),
                                                            IntentExampleRow.active.is_(True))
                             .order_by(IntentExampleRow.id)):
        examples[e.intent_id].append(e)
    return rules, examples


def load_catalog(session: Session, scope: Scope, channel: str, only: set[str] | None = None) -> Catalog:
    """Carrega o catálogo visível (todas as versões de cada slug: a precedência é aplicada em resolve())."""
    rows = visible_intents(session, scope)
    active_ids = [r.id for r in rows if r.active]
    rules, examples = rules_and_examples(session, active_ids)
    intents = [
        Intent(id=r.id, slug=r.slug, name=r.name, category=r.category, scope=r.scope, priority=r.priority,
               review_always=r.review_always, active=r.active,
               channels=tuple(r.channels) if r.channels else None, revision=r.updated_at.isoformat(),
               rules=[Rule(x.id, x.kind, x.pattern, float(x.weight), x.negatable,
                           tuple(x.channels) if x.channels else None) for x in rules.get(r.id, [])],
               examples=[Example(x.id, x.text) for x in examples.get(r.id, [])])
        for r in rows
    ]
    return resolve(intents, channel, only)


def active_version(session: Session, name: str) -> tuple[ClassifierVersion, Thresholds, dict[str, float]]:
    """Versão ativa do classificador: limiares versionados no banco. Precisa ser compatível com o código."""
    row = session.scalar(select(ClassifierVersion).where(ClassifierVersion.name == name,
                                                         ClassifierVersion.active.is_(True)))
    if row is None or row.config.get("engine") != ENGINE_VERSION:
        raise ClassifierUnavailable("versão ativa do classificador ausente ou incompatível com o código")
    t = dict(row.config.get("thresholds") or {})  # type: ignore[arg-type]
    thresholds = Thresholds(**{k: v for k, v in t.items() if k in Thresholds.__dataclass_fields__})
    emb = dict(row.config.get("embeddings") or {})  # type: ignore[arg-type]
    return row, thresholds, {"low": float(emb.get("low", 0.82)), "high": float(emb.get("high", 0.92))}


def message_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def store_result(session: Session, scope: Scope, outcome: Outcome, version: ClassifierVersion, text: str,
                 channel: str, context_count: int, external_ref: str | None, duration_ms: float) -> ClassificationResult:
    d = outcome.decision
    primary = outcome.catalog.get(d.primary)
    row = ClassificationResult(
        trace_id=uuid.uuid4(), client_id=scope.principal.client_id, application_slug=scope.application,
        tenant_id=scope.tenant_id, channel=channel, external_ref=external_ref, message_sha256=message_hash(text),
        message_chars=len(text), context_count=context_count, primary_intent=d.primary,
        primary_intent_id=primary.id if primary else None,
        category=primary.category if primary else "indefinida", score=d.primary_score,
        secondary=[{"slug": c.slug, "score": c.score} for c in d.secondary],
        candidates=[{"slug": c.slug, "score": c.score, "contributions": c.contributions} for c in d.candidates],
        method=d.method, unknown=d.unknown, needs_review=d.needs_review, review_reasons=d.review_reasons,
        degraded=outcome.degraded, classifier_version_id=version.id, supervised_version=outcome.supervised_version, catalog_revision=outcome.catalog.revision,
        duration_ms=duration_ms)
    session.add(row)
    return row


def touch(intent: IntentRow) -> None:
    intent.updated_at = datetime.now().astimezone()
