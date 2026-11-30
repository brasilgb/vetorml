"""Integração da VETORML-04, reservada para a homologação em PostgreSQL descartável."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.conftest import auth_h, build_engine, migrator_settings
from vetorml.models import ApiClient, ClientTenantGrant
from vetorml.security import generate_token, hash_token


@pytest.fixture(scope="module")
def decision_token(tokens):
    token = generate_token()
    with Session(build_engine(migrator_settings())) as session, session.begin():
        session.add(ApiClient(
            name="decision-client", application_slug="vetorleads", token_hash=hash_token(token),
            permissions=["decisions:evaluate", "decisions:read", "decisions:feedback", "decisions:manage",
                         "classification:classify"],
            tenants=[ClientTenantGrant(tenant_id="decision-a"), ClientTenantGrant(tenant_id="decision-b")],
        ))
    return token


def test_decision_persistence_feedback_and_idempotency(client, decision_token):
    headers = {**auth_h(decision_token, "decision-a"), "Idempotency-Key": "parallel-1"}
    body = {"message": "Quero falar com uma pessoa.", "handoff_requested": True}
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(lambda _: client.post("/v1/decisions/evaluate", headers=headers, json=body), range(2))
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert first.json()["strategy"] == "human_handoff"
    trace = first.json()["trace_id"]
    conflict = client.post("/v1/decisions/evaluate", headers=headers, json={**body, "message": "Outra mensagem"})
    assert conflict.status_code == 409
    assert client.get(f"/v1/decisions/{trace}", headers=headers).json() == first.json()
    assert client.get(f"/v1/decisions/{trace}", headers=auth_h(decision_token, "decision-b")).status_code == 404
    response = client.post(f"/v1/decisions/{trace}/feedback", headers=headers, json={"rating": "helpful"})
    assert response.status_code == 201
    with build_engine(migrator_settings()).connect() as connection:
        row = connection.execute(text("SELECT outcome FROM vetorml.decisions WHERE trace_id = :trace"),
                                 {"trace": trace}).scalar_one()
        assert body["message"] not in str(row)


def test_versioned_resources_and_tenant_isolation(client, decision_token):
    url = "/v1/decisions/templates"
    headers = auth_h(decision_token, "decision-a")
    body = {"config": {"content": "Preço sob consulta.", "intent": "consulta_preco"}}
    assert client.post(f"{url}/price", headers=headers, json={**body, "scope": "application"}).status_code == 403
    assert client.post(f"{url}/price", headers=headers, json=body).json()["version"] == 1
    second = client.post(f"{url}/price", headers=headers, json={**body, "active": False})
    assert second.status_code == 201 and second.json()["version"] == 2
    assert client.get(url, headers=headers).json()[-1]["active"] is False
    assert client.get(url, headers=auth_h(decision_token, "decision-b")).json() == []


@pytest.mark.parametrize(("resource", "config"), [
    ("policies", {"require_review": True}),
    ("templates", {"content": "Aguarde o atendimento.", "intent": "atendimento_humano"}),
])
def test_concurrent_config_versions(client, decision_token, resource, config):
    headers = auth_h(decision_token, "decision-b")
    url = f"/v1/decisions/{resource}/concurrent"
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(
            lambda _: client.post(url, headers=headers, json={"config": config}), range(4),
        ))
    assert [r.status_code for r in responses] == [201] * 4
    assert sorted(r.json()["version"] for r in responses) == [1, 2, 3, 4]


def test_rollback_after_classification(client, decision_token, monkeypatch):
    from vetorml.api import decisions

    headers = {**auth_h(decision_token, "decision-b"), "Idempotency-Key": "rollback-evaluation"}
    body = {"message": "Quero falar com alguém", "handoff_requested": True}
    engine = build_engine(migrator_settings())

    def counts():
        with engine.connect() as conn:
            return tuple(conn.scalar(text(f"SELECT count(*) FROM vetorml.{table} WHERE tenant_id = 'decision-b'"))
                         for table in ("decisions", "classification_results"))

    before = counts()

    def fail(*args):
        raise decisions.HTTPException(503, "Falha simulada antes do commit.")

    with monkeypatch.context() as patch:
        patch.setattr(decisions, "visible_outcome", fail)
        assert client.post("/v1/decisions/evaluate", headers=headers, json=body).status_code == 503
    assert counts() == before
    assert client.post("/v1/decisions/evaluate", headers=headers, json=body).status_code == 200
    assert counts() == tuple(count + 1 for count in before)


def test_real_api_role_isolation_on_reused_connection(client, decision_token):
    from vetorml.config import get_settings
    from vetorml.db import bind_scope

    headers = auth_h(decision_token, "decision-b")
    response = client.post("/v1/decisions/evaluate", headers=headers, json={"message": "Oi"})
    assert response.status_code == 200
    query = text("SELECT count(*) FROM vetorml.decisions WHERE trace_id = :trace")
    params = {"trace": response.json()["trace_id"]}
    engine = build_engine(get_settings().model_copy(update={"db_pool_size": 1, "db_max_overflow": 0}))
    try:
        for app, tenant, expected in (("vetorleads", "decision-b", 1), ("vetorleads", "decision-a", 0),
                                       ("vetorsales", "decision-b", 0), (None, None, 0)):
            with Session(engine) as session:
                if app is not None:
                    bind_scope(session, app, tenant)
                assert session.scalar(query, params) == expected
                assert session.execute(text(
                    "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
                )).one() == (False, False)
    finally:
        engine.dispose()


def test_decision_payload_limit(client, decision_token):
    headers = auth_h(decision_token, "decision-b")
    response = client.post("/v1/decisions/evaluate", headers=headers, json={"message": "x" * 65536})
    assert response.status_code == 413
