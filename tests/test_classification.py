"""VETORML-03: testes integrados (PostgreSQL real via scripts/test.sh). Reservados para a homologação final.

Cobrem: catálogo inicial migrado, classificação pela API, isolamento entre aplicações/tenants, RLS, permissões,
precedência de escopo, resultado sem texto da mensagem e feedback.
"""

from __future__ import annotations

import hashlib
import json
from argparse import Namespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from tests.conftest import auth_h, build_engine, migrator_settings
from vetorml import cli
from vetorml.classification.supervised import EMBEDDING_REVISION, load_verified
from vetorml.models import ApiClient, ClientTenantGrant
from vetorml.security import generate_token, hash_token

CLS_ALL = ["classification:classify", "classification:feedback", "classification:manage", "classification:read",
           "classification:write"]


@pytest.fixture(scope="module")
def ctokens(tokens: dict[str, str]) -> dict[str, str]:
    """cw: vetorleads t-100/t-101 com tudo. cc: vetorleads t-100 só classify. cs: vetorsales t-200 com tudo."""
    out = {"cw": generate_token(), "cc": generate_token(), "cs": generate_token()}
    with Session(build_engine(migrator_settings())) as s, s.begin():
        cw = ApiClient(name="c-writer", application_slug="vetorleads", token_hash=hash_token(out["cw"]), permissions=CLS_ALL)
        cw.tenants = [ClientTenantGrant(tenant_id="t-100"), ClientTenantGrant(tenant_id="t-101")]
        cc = ApiClient(name="c-classify", application_slug="vetorleads", token_hash=hash_token(out["cc"]),
                       permissions=["classification:classify"])
        cc.tenants = [ClientTenantGrant(tenant_id="t-100")]
        cs = ApiClient(name="c-sales", application_slug="vetorsales", token_hash=hash_token(out["cs"]), permissions=CLS_ALL)
        cs.tenants = [ClientTenantGrant(tenant_id="t-200")]
        s.add_all([cw, cc, cs])
    return out


def _classify(client: TestClient, token: str, tenant: str, message: str, **extra: object):  # noqa: ANN202
    return client.post("/v1/classification/classify", headers=auth_h(token, tenant),
                       json={"message": message, "channel": "whatsapp", **extra})


def test_seed_catalog_migrated(client: TestClient, ctokens: dict[str, str]) -> None:
    r = client.get("/v1/classification/intents", headers=auth_h(ctokens["cw"], "t-100"))
    assert r.status_code == 200
    slugs = {i["slug"] for i in r.json() if i["scope"] == "global"}
    assert len(slugs) == 16 and "intencao_desconhecida" in slugs
    assert all(not i["writable"] for i in r.json() if i["scope"] == "global")


def test_classify_contract_and_storage_without_text(client: TestClient, ctokens: dict[str, str]) -> None:
    r = _classify(client, ctokens["cc"], "t-100", "Olá! Quanto custa o plano mensal?", external_ref="msg-1")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["primary_intent"]["slug"] == "consulta_preco"
    assert "saudacao" in {s["slug"] for s in body["secondary_intents"]}
    assert body["classifier_version"] == "vetorml-intent@1.0.0"
    for key in ("trace_id", "category", "score", "method", "needs_review", "review_reasons", "catalog_revision"):
        assert key in body
    with Session(build_engine(migrator_settings())) as s:
        row = s.execute(text("SELECT * FROM vetorml.classification_results WHERE trace_id = :t"),
                        {"t": body["trace_id"]}).mappings().one()
    assert row["message_chars"] == len("Olá! Quanto custa o plano mensal?")
    assert "Quanto custa" not in str(dict(row))  # só hash e tamanho


def test_unknown_message(client: TestClient, ctokens: dict[str, str]) -> None:
    body = _classify(client, ctokens["cc"], "t-100", "a reunião do condomínio é na quinta").json()
    if body["unknown"]:
        assert body["primary_intent"]["slug"] == "intencao_desconhecida" and body["needs_review"]


def test_classification_metrics_scope(client, ctokens, monkeypatch, capsys) -> None:
    response = _classify(client, ctokens["cw"], "t-101", "Qual é o preço do plano?")
    assert response.status_code == 200
    engine = build_engine(migrator_settings())
    monkeypatch.setattr(cli, "_session", lambda: Session(engine))
    try:
        cli.cmd_classification_metrics(Namespace(application="vetorleads", tenant="t-101"))
        rows = json.loads(capsys.readouterr().out)["classifications"]
        assert sum(row["total"] for row in rows) == 1
        assert rows[0]["channel"] == "whatsapp"
        assert rows[0]["p95_ms"] >= 0
        cli.cmd_classification_metrics(Namespace(application="vetorsales", tenant="t-101"))
        assert json.loads(capsys.readouterr().out) == {
            "classifications": [], "feedback": [], "signals": [], "provider_errors": 0,
            "reviewed_accuracy": {"reviewed": 0, "correct": 0, "rate": None}}
    finally:
        engine.dispose()


def test_permissions_and_scope(client: TestClient, ctokens: dict[str, str]) -> None:
    assert _classify(client, ctokens["cc"], "t-101", "oi").status_code == 403  # tenant não concedido
    r = client.get("/v1/classification/intents", headers=auth_h(ctokens["cc"], "t-100"))
    assert r.status_code == 403  # sem classification:read
    r = client.post("/v1/classification/intents", headers=auth_h(ctokens["cc"], "t-100"),
                    json={"slug": "x", "name": "x", "category": "x"})
    assert r.status_code == 403


def test_tenant_intent_isolation_and_precedence(client: TestClient, ctokens: dict[str, str]) -> None:
    h100 = auth_h(ctokens["cw"], "t-100")
    r = client.post("/v1/classification/intents", headers=h100, json={
        "slug": "agendamento_banho", "name": "Agendamento de banho", "category": "comercial",
        "keywords": [{"pattern": "agendar banho", "weight": 0.9}], "examples": ["quero agendar banho e tosa"]})
    assert r.status_code == 201, r.text
    own_id = r.json()["id"]
    assert r.json()["rules"][0]["pattern"] == "agendar banho"
    assert _classify(client, ctokens["cw"], "t-100", "quero agendar banho amanhã").json()["primary_intent"]["slug"] \
        == "agendamento_banho"
    # Outro tenant da mesma aplicação e outra aplicação não veem a intenção.
    assert _classify(client, ctokens["cw"], "t-101", "quero agendar banho amanhã").json()["primary_intent"]["slug"] \
        != "agendamento_banho"
    assert client.get(f"/v1/classification/intents/{own_id}", headers=auth_h(ctokens["cw"], "t-101")).status_code == 404
    assert client.get(f"/v1/classification/intents/{own_id}", headers=auth_h(ctokens["cs"], "t-200")).status_code == 404
    # Substituição de uma global pelo tenant (desativando-a no catálogo efetivo).
    r = client.post("/v1/classification/intents", headers=h100,
                    json={"slug": "consulta_preco", "name": "Preço (off)", "category": "comercial"})
    assert r.status_code == 201
    assert client.patch(f"/v1/classification/intents/{r.json()['id']}", headers=h100,
                        json={"active": False}).status_code == 200
    body = _classify(client, ctokens["cw"], "t-100", "quanto custa?").json()
    assert body["primary_intent"]["slug"] != "consulta_preco"
    assert _classify(client, ctokens["cw"], "t-101", "quanto custa?").json()["primary_intent"]["slug"] == "consulta_preco"
    # Slug reservado e global não editável.
    assert client.post("/v1/classification/intents", headers=h100,
                       json={"slug": "intencao_desconhecida", "name": "x", "category": "x"}).status_code == 422
    glob = next(i for i in client.get("/v1/classification/intents", headers=h100).json() if i["scope"] == "global")
    assert client.patch(f"/v1/classification/intents/{glob['id']}", headers=h100, json={"name": "x"}).status_code == 403


def test_examples_and_rules_logical_removal(client: TestClient, ctokens: dict[str, str]) -> None:
    h = auth_h(ctokens["cw"], "t-101")
    intent = client.post("/v1/classification/intents", headers=h, json={
        "slug": "retirada", "name": "Retirada", "category": "logistica"}).json()
    ex = client.post(f"/v1/classification/intents/{intent['id']}/examples", headers=h, json={"text": "posso retirar na loja?"})
    assert ex.status_code == 201
    assert client.post(f"/v1/classification/intents/{intent['id']}/examples", headers=h,
                       json={"text": "posso retirar na loja?"}).status_code == 409
    kw = client.post(f"/v1/classification/intents/{intent['id']}/keywords", headers=h, json={"pattern": "Retirar*"})
    assert kw.status_code == 201 and kw.json()["pattern"] == "retirar*"
    assert client.delete(f"/v1/classification/intents/{intent['id']}/examples/{ex.json()['id']}", headers=h).status_code == 204
    assert client.delete(f"/v1/classification/intents/{intent['id']}/rules/{kw.json()['id']}", headers=h).status_code == 204
    detail = client.get(f"/v1/classification/intents/{intent['id']}", headers=h).json()
    assert detail["examples"] == [] and detail["rules"] == []


def test_application_intent_requires_manage(client: TestClient, ctokens: dict[str, str]) -> None:
    with Session(build_engine(migrator_settings())) as s, s.begin():
        s.execute(text("UPDATE vetorml.api_clients SET permissions = '{classification:write,classification:read}' "
                       "WHERE name = 'c-writer'"))
    try:
        r = client.post("/v1/classification/intents", headers=auth_h(ctokens["cw"], "t-100"),
                        json={"slug": "app_x", "name": "x", "category": "x", "scope": "application"})
        assert r.status_code == 403
    finally:
        with Session(build_engine(migrator_settings())) as s, s.begin():
            s.execute(text("UPDATE vetorml.api_clients SET permissions = :p WHERE name = 'c-writer'"), {"p": CLS_ALL})


def test_feedback_flow(client: TestClient, ctokens: dict[str, str]) -> None:
    h = auth_h(ctokens["cw"], "t-100")
    trace = _classify(client, ctokens["cw"], "t-100", "meu boleto venceu").json()["trace_id"]
    r = client.post("/v1/classification/feedback", headers=h, json={
        "trace_id": trace, "is_correct": False, "correct_intents": ["problema_financeiro"], "message_text": "meu boleto venceu"})
    assert r.status_code == 201 and r.json()["status"] == "pending"
    assert client.post("/v1/classification/feedback", headers=h, json={
        "trace_id": trace, "is_correct": False, "correct_intents": ["nao_existe"]}).status_code == 422
    # Outro tenant não enxerga o resultado.
    assert client.post("/v1/classification/feedback", headers=auth_h(ctokens["cw"], "t-101"),
                       json={"trace_id": trace, "is_correct": True}).status_code == 404
    assert client.get(f"/v1/classification/results/{trace}", headers=h).status_code == 200
    assert client.get(f"/v1/classification/results/{trace}", headers=auth_h(ctokens["cs"], "t-200")).status_code == 404


def test_api_role_rls_blocks_cross_tenant_and_global_writes(api_conn: object) -> None:
    conn = api_conn
    conn.execute(text("SELECT set_config('vetorml.application', 'vetorsales', true), "  # type: ignore[attr-defined]
                      "set_config('vetorml.tenant_id', 't-200', true)"))
    rows = conn.execute(text("SELECT count(*) FROM vetorml.intents WHERE tenant_id = 't-100'")).scalar()  # type: ignore[attr-defined]
    assert rows == 0
    assert conn.execute(text("SELECT count(*) FROM vetorml.classification_results")).scalar() == 0  # type: ignore[attr-defined]
    with pytest.raises(DBAPIError):
        conn.execute(text("INSERT INTO vetorml.intents (scope, slug, name, category, created_by) "  # type: ignore[attr-defined]
                          "VALUES ('global', 'hack', 'x', 'x', 'x')"))


def test_api_role_cannot_delete(api_conn: object) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        api_conn.execute(text("DELETE FROM vetorml.intent_examples"))  # type: ignore[attr-defined]


def test_verified_model_and_graceful_fallback(client, ctokens, tmp_path, monkeypatch):
    from vetorml.api import classification

    artifact = tmp_path / "model.json"
    artifact.write_text(json.dumps({
        "schema": 1, "version": "test-1", "algorithm": "lexical-ridge",
        "embeddings": EMBEDDING_REVISION, "dataset_sha256": "0" * 64,
        "labels": ["consulta_preco", "intencao_desconhecida"],
        "blocks": {"lexical": {"vocabulary": ["w:preco"], "idf": [1], "weights": [[1, 0]], "bias": [0, 0]}},
        "policy": {"primary": 0.4, "secondary": 0.4, "review": 0.6, "margin": 0.1},
    }))
    expected_hash = hashlib.sha256(artifact.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="hash diverge"):
        load_verified(artifact, "1" * 64, None)
    settings = classification.get_settings().model_copy(update={
        "supervised_artifact": artifact, "supervised_sha256": expected_hash,
    })
    monkeypatch.setattr(classification, "get_settings", lambda: settings)
    response = _classify(client, ctokens["cw"], "t-101", "Qual o preço?")
    assert response.status_code == 200
    assert response.json()["classifier_version"] == "vetorml-intent@test-1"
    assert response.json()["method"] == "supervised"
    assert response.json()["primary_intent"]["slug"] == "consulta_preco"
    masked = _classify(client, ctokens["cw"], "t-100", "Qual o preço?")
    assert masked.status_code == 200 and masked.json()["unknown"]
    settings.supervised_sha256 = "1" * 64
    response = _classify(client, ctokens["cw"], "t-101", "Qual o preço?")
    assert response.status_code == 200
    assert response.json()["classifier_version"] == "vetorml-intent@1.0.0"
    assert response.json()["needs_review"] and "degraded" in response.json()["review_reasons"]


def test_critical_indexes(migrated):
    expected = {
        "ux_kb_owner_slug", "ux_docs_external", "ux_jobs_pending", "ix_jobs_claim", "ix_chunks_tsv",
        "ux_classifier_versions_active", "ux_intents_owner_slug", "ux_intent_rules_pattern",
        "ux_intent_examples_text", "ix_class_results_scope", "ix_class_results_review",
        "ix_class_feedback_pending", "decisions_application_slug_tenant_id_idempotency_key_key",
        "ix_decision_feedback_trace",
    }
    with build_engine(migrator_settings()).connect() as connection:
        found = set(connection.scalars(text("""
            SELECT c.relname
            FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'vetorml' AND i.indisvalid AND i.indisready
        """)))
    assert expected <= found


@pytest.mark.parametrize(("assignment", "sqlstate"), [
    ("status = 'invalid'", "23514"),
    ("source = 'invalid'", "23514"),
    ("source_reliability = 'invalid'", "23514"),
    ("expected_outcome = repeat('x', 501)", "23514"),
    ("corrected_secondary = ARRAY['a','b','c','d','e']", "23514"),
    ("decision_trace_id = '00000000-0000-0000-0000-000000000001'", "23503"),
])
def test_feedback_schema_rejects_invalid_values(client, ctokens, assignment, sqlstate):
    trace = _classify(client, ctokens["cw"], "t-100", "Olá").json()["trace_id"]
    response = client.post("/v1/classification/feedback", headers=auth_h(ctokens["cw"], "t-100"),
                           json={"trace_id": trace, "is_correct": True})
    assert response.status_code == 201
    with build_engine(migrator_settings()).begin() as connection, pytest.raises(IntegrityError) as failure:
        connection.execute(text(f"UPDATE vetorml.classification_feedback SET {assignment} WHERE id = :id"),
                           {"id": response.json()["id"]})
    assert failure.value.orig.sqlstate == sqlstate


def test_curated_feedback_export_requires_verified_tenant(client, ctokens, monkeypatch, capsys):
    from vetorml import cli

    engine = build_engine(migrator_settings())
    monkeypatch.setattr(cli, "_session", lambda: Session(engine))
    feedback = {}
    for tenant in ("t-100", "t-101"):
        message = f"Mensagem de curadoria para {tenant}"
        trace = _classify(client, ctokens["cw"], tenant, message).json()["trace_id"]
        response = client.post("/v1/classification/feedback", headers=auth_h(ctokens["cw"], tenant),
                               json={"trace_id": trace, "is_correct": True, "message_text": message})
        assert response.status_code == 201
        feedback[tenant] = str(response.json()["id"])
    export = ["export-feedback", "--application", "vetorleads", "--tenant", "t-100"]
    cli.main(export)
    # Outras suítes podem gravar feedback, mas nenhum está verificado neste escopo.
    assert not capsys.readouterr().out
    for feedback_id in feedback.values():
        cli.main(["feedback-review", feedback_id, "--approve", "--reviewer", "teste"])
    capsys.readouterr()
    cli.main(export)
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [str(row["feedback_id"]) for row in rows] == [feedback["t-100"]]
    cli.main(["feedback-review", feedback["t-100"], "--incorporate", "--reviewer", "teste"])
    capsys.readouterr()
    cli.main(export)
    assert not capsys.readouterr().out
    engine.dispose()
