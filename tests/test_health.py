from __future__ import annotations

from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from tests.conftest import ROOT
import vetorml.api.health as health_module


def test_health_ok(client: TestClient) -> None:
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_ready_checks_db_and_pgvector(client: TestClient) -> None:
    r = client.get("/ready")
    assert r.status_code == 200
    head = ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini"))).get_current_head()
    assert r.json() == {"status": "ready", "schema_revision": head}


def test_db_outage_simulated(client: TestClient, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Simulado: aponta o engine para uma porta sem PostgreSQL. /health segue 200, /ready cai e volta."""
    dead = create_engine("postgresql+psycopg://x:y@127.0.0.1:1/none", connect_args={"connect_timeout": 1})
    monkeypatch.setattr(health_module, "get_engine", lambda: dead)
    assert client.get("/health").status_code == 200
    r = client.get("/ready")
    assert r.status_code == 503
    assert r.json() == {"status": "unavailable"}
    monkeypatch.undo()
    assert client.get("/ready").status_code == 200


def test_request_id_is_propagated_or_generated(client: TestClient) -> None:
    assert client.get("/health", headers={"X-Request-ID": "abc-123"}).headers["X-Request-ID"] == "abc-123"
    generated = client.get("/health", headers={"X-Request-ID": "bad id\n"}).headers["X-Request-ID"]
    assert len(generated) == 32 and generated != "bad id\n"


def test_openapi_contract(client: TestClient) -> None:
    spec = client.get("/openapi.json").json()
    assert {
        "/health", "/ready", "/v1/applications/{application}/tenants/{tenant_id}/scope",
        "/v1/knowledge/bases", "/v1/knowledge/documents", "/v1/knowledge/documents/{document_id}",
        "/v1/knowledge/documents/{document_id}/reindex", "/v1/knowledge/jobs/{job_id}", "/v1/knowledge/search",
        "/v1/classification/classify", "/v1/decisions/evaluate", "/v1/decisions/{trace_id}/feedback",
    } <= set(spec["paths"])
    assert set(spec["paths"]["/v1/knowledge/documents/{document_id}"]) == {"get", "delete"}
