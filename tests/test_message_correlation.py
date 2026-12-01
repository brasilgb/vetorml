"""VETORML-09.2: correlação por mensagem, dataset versionado e indicadores, com dados sintéticos."""
from __future__ import annotations

import hashlib
import json
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.conftest import auth_h, build_engine, migrator_settings
from vetorml import cli, dataset
from vetorml.models import ApiClient, ClientTenantGrant
from vetorml.security import generate_token, hash_token

A, B = "corr-a", "corr-b"


@pytest.fixture(scope="module")
def token(tokens):
    value = generate_token()
    with Session(build_engine(migrator_settings())) as session, session.begin():
        session.add(ApiClient(
            name="correlation-client", application_slug="vetorleads", token_hash=hash_token(value),
            permissions=["decisions:evaluate", "decisions:read", "decisions:feedback",
                         "classification:classify", "classification:feedback"],
            tenants=[ClientTenantGrant(tenant_id=A), ClientTenantGrant(tenant_id=B)],
        ))
    return value


def conversation(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()


def evaluate(client, token, tenant, message, conv, key):  # noqa: ANN001, ANN201
    response = client.post("/v1/decisions/evaluate", json={"message": message, "channel": "whatsapp",
                                                            "conversation_ref": conv},
                           headers={**auth_h(token, tenant), "Idempotency-Key": key})
    assert response.status_code == 200, response.text
    return response.json()


def signal(client, token, tenant, trace, name, event, at):  # noqa: ANN001, ANN201
    return client.post(f"/v1/decisions/{trace}/feedback", headers=auth_h(token, tenant),
                       json={"signal": name, "event_key": event, "occurred_at": at.isoformat()})


def approve(feedback_id: int, at: datetime) -> None:
    with build_engine(migrator_settings()).begin() as connection:
        connection.execute(text("""
            UPDATE vetorml.classification_feedback
            SET status = 'approved', source_reliability = 'verified', reviewed_by = 'curador', reviewed_at = :at
            WHERE id = :id
        """), {"id": feedback_id, "at": at})


def test_signal_feedback_is_idempotent_ordered_and_scoped(client, token):
    decision = evaluate(client, token, A, "Promoção imperdível só hoje", conversation("c-sig"), "sig-msg-1")
    trace = decision["trace_id"]
    now = datetime.now(timezone.utc)
    event = "e" * 64
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: signal(client, token, A, trace, "folder_spam", event, now), range(4)))
    codes = sorted(r.status_code for r in responses)
    assert codes == [200, 200, 200, 201]
    assert len({r.json()["feedback_id"] for r in responses}) == 1
    assert sum(r.json()["replayed"] for r in responses) == 3
    # Mesmo evento com outro sinal: conflito, nada é sobrescrito.
    assert signal(client, token, A, trace, "folder_deleted", event, now).status_code == 409
    # Outro tenant não enxerga a decisão nem o evento.
    assert signal(client, token, B, trace, "folder_spam", "f" * 64, now).status_code == 404
    # Validação: sinal sem chave/instante, sinal e rating juntos, sinal fora do catálogo.
    url = f"/v1/decisions/{trace}/feedback"
    assert client.post(url, headers=auth_h(token, A), json={"signal": "folder_spam"}).status_code == 422
    assert client.post(url, headers=auth_h(token, A), json={
        "signal": "folder_spam", "rating": "helpful", "event_key": "g" * 64, "occurred_at": now.isoformat()}).status_code == 422
    assert client.post(url, headers=auth_h(token, A), json={
        "signal": "clicked", "event_key": "g" * 64, "occurred_at": now.isoformat()}).status_code == 422
    # Avaliação explícita continua funcionando sem event_key.
    assert client.post(url, headers=auth_h(token, A), json={"rating": "helpful"}).status_code == 201
    with build_engine(migrator_settings()).connect() as connection:
        rows = connection.execute(text("""
            SELECT signal, rating FROM vetorml.decision_feedback WHERE trace_id = :trace ORDER BY signal NULLS LAST
        """), {"trace": trace}).all()
        stored = connection.execute(text("SELECT conversation_ref FROM vetorml.decisions WHERE trace_id = :t"),
                                    {"t": trace}).scalar_one()
    assert rows == [("folder_spam", None), (None, "helpful")]
    assert stored == conversation("c-sig")


def test_dataset_versioned_minimized_deduplicated_and_split_by_conversation(client, token, tmp_path):
    base = datetime.now(timezone.utc) - timedelta(minutes=5)
    feedback_ids = []
    samples = [  # (tenant, conversa, mensagem, correto?, rótulo corrigido)
        (A, "c1", "Quanto custa o plano? Meu e-mail é ana@example.com", False, "consulta_preco"),
        (A, "c1", "Pode me ligar no (11) 98888-7777?", True, None),
        (A, "c2", "Quanto custa o plano? Meu e-mail é bia@example.com", False, "consulta_preco"),  # duplicata
        (A, "c3", "Quero cancelar", False, "solicitacao_cancelamento"),
        (A, "c4", "Quero cancelar", False, "reclamacao"),  # mesmo texto, rótulo em conflito
        (B, "c9", "Mensagem do outro tenant", True, None),
    ]
    for index, (tenant, conv, message, correct, label) in enumerate(samples):
        decision = evaluate(client, token, tenant, message, conversation(conv), f"ds-{index}")
        body = {"trace_id": decision["classification_trace_id"], "decision_trace_id": decision["trace_id"],
                "is_correct": correct, "correct_intents": [label] if label else [], "message_text": message}
        response = client.post("/v1/classification/feedback", headers=auth_h(token, tenant), json=body)
        assert response.status_code == 201, response.text
        feedback_ids.append(response.json()["id"])
        approve(response.json()["id"], base)
    # Pendente: não entra.
    pending = evaluate(client, token, A, "Ainda não revisado", conversation("c5"), "ds-pending")
    client.post("/v1/classification/feedback", headers=auth_h(token, A), json={
        "trace_id": pending["classification_trace_id"], "is_correct": True, "message_text": "Ainda não revisado"})
    # Sinais fora de ordem de chegada: o último pelo occurred_at vale.
    spam = evaluate(client, token, A, "Ganhe dinheiro rápido", conversation("c6"), "ds-signal")
    assert signal(client, token, A, spam["trace_id"], "folder_not_spam", "s2" * 16, base + timedelta(seconds=2)).status_code == 201
    assert signal(client, token, A, spam["trace_id"], "folder_spam", "s1" * 16, base + timedelta(seconds=1)).status_code == 201

    as_of = datetime.now(timezone.utc)
    engine = build_engine(migrator_settings())
    with Session(engine) as session:
        first = dataset.build(session, "vetorleads", A, as_of, "seed-x")
        second = dataset.build(session, "vetorleads", A, as_of, "seed-x")
        before = dataset.build(session, "vetorleads", A, base - timedelta(minutes=1), "seed-x")
        other = dataset.build(session, "vetorleads", B, as_of, "seed-x")
    assert first.files() == second.files() and first.manifest() == second.manifest()
    assert before.manifest()["files"]["train.jsonl"]["rows"] == 0  # corte temporal respeitado

    examples = [example for rows in first.splits.values() for example in rows]
    texts = [example["text"] for example in examples]
    assert len(examples) == 2 and first.stats["duplicates"] == 1 and first.stats["label_conflicts"] == 2
    assert not any("@" in value or "98888" in value for value in texts)
    assert "[email]" in texts[0] or "[email]" in texts[1]
    assert all(example["provenance"]["decision_trace_id"] and example["provenance"]["classifier_version"]
               for example in examples)
    assert "Ainda não revisado" not in json.dumps(first.splits) and "outro tenant" not in json.dumps(first.splits)
    assert [example["text"] for rows in other.splits.values() for example in rows] == ["Mensagem do outro tenant"]
    # A mesma conversa nunca aparece em duas partições.
    groups: dict[str, set[str]] = {}
    for example in examples:
        groups.setdefault(example["group"], set()).add(example["split"])
    assert all(len(splits) == 1 for splits in groups.values())
    assert dataset.split_for("message-a", "seed-x") == dataset.split_for("message-a", "seed-x")

    [implicit] = [row for row in first.signals if row["decision_trace_id"] == spam["trace_id"]]
    assert implicit["final_signal"] == "folder_not_spam"
    assert implicit["signal_sequence"] == ["folder_spam", "folder_not_spam"]
    assert "text" not in implicit and implicit["kind"] == "implicit"

    manifest = dataset.write(first, tmp_path, "v-test")
    target = tmp_path / "v-test"
    for name, meta in manifest["files"].items():
        assert hashlib.sha256((target / name).read_bytes()).hexdigest() == meta["sha256"]
    assert oct((target / "train.jsonl").stat().st_mode & 0o777) == "0o600"
    with pytest.raises(FileExistsError):
        dataset.write(first, tmp_path, "v-test")
    engine.dispose()


def test_indicators_match_persisted_records(client, token, monkeypatch, capsys):
    engine = build_engine(migrator_settings())
    monkeypatch.setattr(cli, "_session", lambda: Session(engine))
    cli.cmd_classification_metrics(Namespace(application="vetorleads", tenant=A))
    report = json.loads(capsys.readouterr().out)
    scope = {"app": "vetorleads", "tenant": A}
    with engine.connect() as connection:
        expected = connection.execute(text("""
            SELECT count(*), count(*) FILTER (WHERE unknown), count(*) FILTER (WHERE needs_review),
                   count(*) FILTER (WHERE degraded)
            FROM vetorml.classification_results WHERE application_slug = :app AND tenant_id = :tenant
        """), scope).one()
        pending = connection.scalar(text("""
            SELECT count(*) FROM vetorml.classification_feedback
            WHERE application_slug = :app AND tenant_id = :tenant AND status = 'pending'
        """), scope)
        reviewed = connection.execute(text("""
            SELECT count(*), count(*) FILTER (WHERE is_correct) FROM vetorml.classification_feedback
            WHERE application_slug = :app AND tenant_id = :tenant
              AND status IN ('approved', 'incorporated') AND source_reliability = 'verified'
        """), scope).one()
        signals = dict(connection.execute(text("""
            SELECT signal, count(*) FROM vetorml.decision_feedback
            WHERE application_slug = :app AND tenant_id = :tenant AND signal IS NOT NULL GROUP BY signal
        """), scope).all())
    rows = report["classifications"]
    assert expected[0] > 0
    assert (sum(r["total"] for r in rows), sum(r["inconclusive"] for r in rows),
            sum(r["needs_review"] for r in rows), sum(r["degraded"] for r in rows)) == tuple(expected)
    assert sum(r["total"] for r in report["feedback"] if r["status"] == "pending") == pending
    assert report["reviewed_accuracy"]["reviewed"] == reviewed[0]
    assert report["reviewed_accuracy"]["rate"] == round(reviewed[1] / reviewed[0], 4)
    assert {r["signal"]: r["total"] for r in report["signals"]} == signals
    assert report["provider_errors"] == 0
    engine.dispose()


def test_lexical_support_ignores_single_term_queries():
    from vetorml.config import Settings
    from vetorml.knowledge.search import lexical_support

    settings = Settings.model_construct(search_min_lexical_coverage=0.34)
    assert not lexical_support(1, 1, settings)  # "Como ajusto isso?" → {ajust}
    assert lexical_support(2, 1, settings)
    assert not lexical_support(4, 1, settings)  # 0,25 < 0,34
    assert not lexical_support(0, 0, settings)


def test_commercial_feedback_is_idempotent_and_stays_out_of_triage_dataset(client, token):
    decision = evaluate(client, token, A, "Quero comprar", conversation("commercial"), "commercial-1")
    trace = decision["trace_id"]
    now = datetime.now(timezone.utc)
    event = "won:" + "a" * 60

    assert signal(client, token, A, trace, "commercial_won", event, now).status_code == 201
    assert signal(client, token, A, trace, "commercial_won", event, now).status_code == 200
    assert signal(client, token, B, trace, "commercial_won", event, now).status_code == 404
    with Session(build_engine(migrator_settings())) as session:
        rows = session.execute(text("""
            SELECT signal FROM vetorml.decision_feedback WHERE trace_id = :trace
        """), {"trace": trace}).all()
        exported = dataset.build(session, "vetorleads", A, now + timedelta(minutes=1), "commercial")
    assert rows == [("commercial_won",)]
    assert all(row["decision_trace_id"] != trace for row in exported.signals)
