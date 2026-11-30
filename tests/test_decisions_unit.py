from __future__ import annotations

import importlib
import threading
import uuid
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from vetorml.api import decisions
from vetorml.api.classification import IntentScore
from vetorml.auth import PERMISSIONS, Principal, Scope
from vetorml.config import Settings
from vetorml.decisions import providers
from vetorml.decisions.engine import ApprovedTemplate, DecisionEngine, Policy, Reference


SCOPE = Scope(Principal(1, "app-client", "app", frozenset({"t1", "t2"}), frozenset(PERMISSIONS)), "t1")
INTENT = IntentScore(slug="consulta_preco", name="Preço", category="comercial", score=0.93)
REF = Reference(base_id=3, document_id=9, version=1, chunk_id=4, score=0.85)


def evaluate(**changes):
    options = dict(intent=INTENT, review_reasons=[], channel="webchat", handoff_requested=False,
                   policies=[], mandatory=[], approved_response=None, recover=Mock(return_value=[]),
                   generate=Mock(return_value=None), action_catalog={"create_lead"}, can_suggest=True,
                   can_generate=False, can_read_knowledge=True, can_clarify=True)
    return DecisionEngine().evaluate(**(options | changes))


def stored(**changes):
    return decisions.DecisionOut(
        trace_id=uuid.uuid4(), primary_intent=INTENT, secondary_intents=[], classification_trace_id=uuid.uuid4(),
        strategy="no_action", reason="teste", policy_version="builtin@1.0.0", mandatory_policy_versions=[],
        template_version=None, engine_version="1.0.0", classifier_version="test@1.0.0", duration_ms=1, **changes,
    )


def test_direct_before_search():
    recover = Mock()
    assert evaluate(approved_response="Resposta aprovada.", recover=recover).strategy == "direct_response"
    recover.assert_not_called()


def test_knowledge_before_clarification_and_generation():
    generate = Mock()
    result = evaluate(recover=Mock(return_value=[REF]), generate=generate, can_generate=True)
    assert result.strategy == "knowledge_response"
    assert result.references == [REF]
    generate.assert_not_called()


def test_insufficient_knowledge_and_no_action():
    assert evaluate().strategy == "request_clarification"
    assert evaluate(can_clarify=False, policies=[Policy(strategies=["no_action"])]).strategy == "no_action"


def test_policy_precedence_and_match():
    tenant = Policy(intents={"consulta_preco"}, channels={"webchat"}, strategies=["direct_response"])
    app = Policy(strategies=["human_handoff"])
    assert evaluate(policies=[tenant, app], approved_response="Confirmado.").strategy == "direct_response"
    assert evaluate(policies=[tenant, app], channel="email").strategy == "human_handoff"


def test_mandatory_limits_cannot_be_lowered():
    tenant = Policy(min_score=0, strategies=["direct_response", "human_handoff"])
    policy = Policy(min_score=0.95)
    assert evaluate(policies=[tenant], mandatory=[policy], approved_response="Aprovada").needs_review
    restriction = Policy(strategies=["human_handoff"])
    assert evaluate(policies=[tenant], mandatory=[restriction], approved_response="Aprovada").strategy == "human_handoff"


@pytest.mark.parametrize("changes", [
    {"handoff_requested": True},
    {"review_reasons": ["sensitive_intent"]},
    {"intent": INTENT.model_copy(update={"slug": "atendimento_humano"})},
    {"mandatory": [Policy(require_review=True)]},
])
def test_protected_handoff(changes):
    recover = Mock()
    result = evaluate(policies=[Policy(strategies=["no_action"])], recover=recover, **changes)
    assert result.strategy == "human_handoff" and result.needs_review
    recover.assert_not_called()


def test_action_requires_matching_policy_catalog_and_review():
    assert not evaluate().actions
    rules = Policy(strategies=["suggest_action"], actions={"create_lead", "shell"})
    result = evaluate(policies=[rules])
    assert result.actions == ["create_lead"] and result.needs_review
    assert not evaluate(policies=[rules], can_suggest=False).actions
    assert not evaluate(policies=[rules], mandatory=[Policy()]).actions
    assert not evaluate(policies=[rules], review_reasons=["ambiguous"]).actions


def test_generation_and_fallback():
    policy = Policy(strategies=["generative_response", "knowledge_response"], allow_generative=True)
    recover = Mock(return_value=[REF])
    generate = Mock(return_value="Composição simulada")
    assert not Settings().generative_enabled
    assert evaluate(policies=[policy], recover=recover, generate=generate).strategy == "knowledge_response"
    generate.assert_not_called()
    assert evaluate(policies=[policy], recover=recover, generate=generate, can_generate=True).used_generative
    generate.return_value = None
    assert evaluate(policies=[policy], recover=recover, generate=generate,
                    can_generate=True).strategy == "knowledge_response"
    assert evaluate(policies=[policy], mandatory=[Policy()], recover=recover, generate=generate,
                    can_generate=True).strategy == "knowledge_response"


def test_templates_only_substitute_declared_server_variables():
    template = ApprovedTemplate(intent=INTENT.slug, content="Retorno de ${application}.", variables={"application"})
    assert template.render({}) is None
    assert template.render({"application": "$tenant_id"}) == "Retorno de $tenant_id."
    with pytest.raises(ValidationError):
        ApprovedTemplate(intent=INTENT.slug, content="${application.__class__}")
    with pytest.raises(ValidationError):
        ApprovedTemplate(intent=INTENT.slug, content="$secret", variables={"secret"})


def test_provider_availability_and_validated_usage(monkeypatch):
    output, usage = providers.compose("simulated", [REF], 1, 64)
    assert output and usage.status == "ok" and usage.output_tokens
    assert providers.compose("missing", [REF], 1, 64)[1].status == "unavailable"
    provider = Mock()
    monkeypatch.setitem(providers.PROVIDERS, "test", provider)
    provider.compose.return_value = {"text": "x", "chunk_ids": [999], "output_tokens": 1}
    assert providers.compose("test", [REF], 1, 64)[1].status == "invalid"
    provider.compose.return_value = {"text": "x", "chunk_ids": [REF.chunk_id], "output_tokens": 100}
    assert providers.compose("test", [REF], 1, 64)[1].status == "invalid"
    provider.compose.side_effect = RuntimeError("private input")
    assert providers.compose("test", [REF], 1, 64)[1].status == "failure"


def test_provider_timeout(monkeypatch):
    release = threading.Event()
    provider = Mock()
    provider.compose.side_effect = lambda *a, **kw: release.wait(timeout=1)
    monkeypatch.setitem(providers.PROVIDERS, "test", provider)
    try:
        output, usage = providers.compose("test", [REF], 0.01, 64)
        assert output is None and usage.status == "timeout"
    finally:
        release.set()


def test_replay_same_request_and_conflict(monkeypatch):
    result = stored()
    replay = Mock(return_value={"request_fingerprint": "same", "outcome": result.model_dump()})
    monkeypatch.setattr(decisions.store, "replay", replay)
    session = Mock()
    assert decisions.replay_result(session, SCOPE, "one", "same") == result
    replay.assert_called_once_with(session, SCOPE, "one")
    with pytest.raises(HTTPException, match="409"):
        decisions.replay_result(session, SCOPE, "one", "different")


def test_scope_bound_to_idempotency_and_admin_publication(monkeypatch):
    session = Mock()
    session.execute.return_value.scalar_one.return_value = 1
    body = decisions.PolicyIn(scope="application", config=Policy())
    tenant_manager = Scope(Principal(2, "tenant", "app", frozenset({"t1"}), frozenset({"decisions:manage"})), "t1")
    with pytest.raises(HTTPException, match="403"):
        decisions.publish_config("policies", "x", body, tenant_manager, session)
    session.execute.assert_not_called()
    decisions.publish_config("policies", "x", body, SCOPE, session)
    assert session.execute.call_args_list[0].args[1]["tenant"] == ""
    assert session.execute.call_args_list[1].args[1]["app"] == "app"
    session.commit.assert_called_once()


def test_references_recheck_scope_and_excerpt_never_in_stored_outcome(monkeypatch):
    result = stored(references=[REF])
    session = Mock()
    monkeypatch.setattr(decisions, "readable_base_ids", lambda *_: [])
    with pytest.raises(HTTPException, match="404"):
        decisions.visible_outcome(session, SCOPE, result.model_dump())
    monkeypatch.setattr(decisions, "readable_base_ids", lambda *_: [3])
    session.execute.return_value.mappings.return_value = [
        {"id": 4, "knowledge_base_id": 3, "document_id": 9, "version": 1, "excerpt": "dado de evidência"}
    ]
    assert decisions.visible_outcome(session, SCOPE, result.model_dump()).evidence_excerpts[0].content == "dado de evidência"
    assert "dado de evidência" not in result.model_dump_json()


def test_schema_and_migration_permission_contract():
    from vetorml.main import app

    migration = importlib.import_module("migrations.versions.0004_decisions")
    assert set(PERMISSIONS) == set(migration.PERMISSIONS + migration.DECISION_PERMISSIONS)
    schema = app.openapi()
    assert schema["info"]["version"] == "0.4.0"
    assert "/v1/decisions/evaluate" in schema["paths"]
    assert "/v1/decisions/{trace_id}/feedback" in schema["paths"]


def test_evaluate_persists_only_after_classification_and_reuses_response(monkeypatch):
    from vetorml.api.classification import ClassifyOut

    classified = ClassifyOut(
        trace_id=uuid.uuid4(), primary_intent=INTENT, secondary_intents=[], category=INTENT.category,
        score=INTENT.score, method="rules", unknown=False, needs_review=False, review_reasons=[],
        classifier_version="test@1", catalog_revision="test", candidates=[], timings_ms={},
    )
    classify = Mock(return_value=classified)
    monkeypatch.setattr(decisions, "classify_scoped", classify)
    monkeypatch.setattr(decisions.store, "configurations", lambda *_: [])
    replay = Mock(return_value=None)
    monkeypatch.setattr(decisions.store, "replay", replay)
    session = Mock()
    session.scalars.return_value = []
    body = decisions.EvaluateIn(message="Quanto custa? Segredo-privado", handoff_requested=True)
    first = decisions.evaluate(body, SCOPE, session, "publish-once")
    insert = session.execute.call_args.args[1]
    assert first.strategy == "human_handoff" and first.classification_trace_id == classified.trace_id
    assert "Segredo-privado" not in insert["outcome"]
    calls = [call[0] for call in session.method_calls]
    assert calls.index("flush") < calls.index("execute") < calls.index("commit")
    replay.return_value = {"request_fingerprint": insert["fingerprint"], "outcome": first.model_dump()}
    assert decisions.evaluate(body, SCOPE, session, "publish-once") == first
    classify.assert_called_once()
    session.commit.assert_called_once()
