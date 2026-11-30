"""Testes de integração contra um PostgreSQL+pgvector real e descartável (ver scripts/test.sh).

A API usa a credencial vetorml_api (variáveis VETORML_*); preparação e migração usam vetorml_migrator.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from vetorml.config import Settings
from vetorml.db import build_engine
from vetorml.models import ApiClient, Application, ClientTenantGrant
from vetorml.security import generate_token, hash_token

ROOT = Path(__file__).resolve().parents[1]


def migrator_settings() -> Settings:
    return Settings(
        db_user="vetorml_migrator",
        db_password_file=Path(os.environ["VETORML_TEST_MIGRATOR_PASSWORD_FILE"]),
    )


@pytest.fixture(scope="session")
def migrated() -> None:
    env = {
        **os.environ,
        "VETORML_DB_USER": "vetorml_migrator",
        "VETORML_DB_PASSWORD_FILE": os.environ["VETORML_TEST_MIGRATOR_PASSWORD_FILE"],
    }
    subprocess.run(["alembic", "downgrade", "base"], cwd=ROOT, env=env, check=True)
    subprocess.run(["alembic", "upgrade", "head"], cwd=ROOT, env=env, check=True)


@pytest.fixture(scope="session")
def tokens(migrated: None) -> dict[str, str]:
    """Duas aplicações, três credenciais: A (vetorleads/t-100,t-101), B (vetorsales/t-200), C (desativada)."""
    out = {"a": generate_token(), "b": generate_token(), "disabled": generate_token()}
    with Session(build_engine(migrator_settings())) as s, s.begin():
        s.add_all([Application(slug="vetorleads", name="VetorLeads"), Application(slug="vetorsales", name="VetorSales")])
        s.flush()
        a = ApiClient(name="test-a", application_slug="vetorleads", token_hash=hash_token(out["a"]))
        a.tenants = [ClientTenantGrant(tenant_id="t-100"), ClientTenantGrant(tenant_id="t-101")]
        b = ApiClient(name="test-b", application_slug="vetorsales", token_hash=hash_token(out["b"]))
        b.tenants = [ClientTenantGrant(tenant_id="t-200")]
        c = ApiClient(name="test-c", application_slug="vetorleads", token_hash=hash_token(out["disabled"]), active=False)
        c.tenants = [ClientTenantGrant(tenant_id="t-100")]
        s.add_all([a, b, c])
    return out


@pytest.fixture(scope="session")
def client(migrated: None) -> Iterator[TestClient]:
    from vetorml.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture
def api_conn() -> Iterator[object]:
    from vetorml.db import get_engine

    with get_engine().connect() as conn:
        yield conn
        conn.rollback()


def scalar(conn: object, sql: str) -> object:
    return conn.execute(text(sql)).scalar_one()  # type: ignore[attr-defined]


# ---------------------------------------------------------------- VETORML-02: base de conhecimento

import sys  # noqa: E402

sys.path.insert(0, str(ROOT / "eval"))

from corpus import CorpusDoc, build  # noqa: E402

PERMS_ALL = ["knowledge:manage", "knowledge:read", "knowledge:search", "knowledge:write"]


def worker_settings() -> Settings:
    return Settings(
        db_user="vetorml_worker",
        db_password_file=Path(os.environ["VETORML_TEST_WORKER_PASSWORD_FILE"]),
        db_statement_timeout_ms=60000,
        embed_threads=2,
    )


def auth_h(token: str, tenant: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "X-Tenant-ID": tenant}


@pytest.fixture(scope="session")
def provider():  # noqa: ANN201
    from vetorml.knowledge.search import load_provider
    from vetorml.config import get_settings

    return load_provider(get_settings())


@pytest.fixture(scope="session")
def worker(migrated: None, provider: object):  # noqa: ANN201
    from vetorml.worker import Worker

    return Worker(worker_settings(), build_engine(worker_settings(), "vetorml-worker-test"), provider)  # type: ignore[arg-type]


def drain(worker: object) -> int:
    n = 0
    while worker.run_once():  # type: ignore[attr-defined]
        n += 1
    return n


@pytest.fixture(scope="session")
def ktokens(tokens: dict[str, str]) -> dict[str, str]:
    """Credenciais com permissões granulares.

    kw: vetorleads, t-100/t-101, todas as permissões.   kr: vetorleads, t-100, só read+search.
    ks: vetorsales, t-200, todas.                        tokens['a'] (test-a): sem permissões de conhecimento.
    """
    out = {"kw": generate_token(), "kr": generate_token(), "ks": generate_token()}
    with Session(build_engine(migrator_settings())) as s, s.begin():
        kw = ApiClient(name="k-writer", application_slug="vetorleads", token_hash=hash_token(out["kw"]),
                       permissions=PERMS_ALL)
        kw.tenants = [ClientTenantGrant(tenant_id="t-100"), ClientTenantGrant(tenant_id="t-101")]
        kr = ApiClient(name="k-reader", application_slug="vetorleads", token_hash=hash_token(out["kr"]),
                       permissions=["knowledge:read", "knowledge:search"])
        kr.tenants = [ClientTenantGrant(tenant_id="t-100")]
        ks = ApiClient(name="k-sales", application_slug="vetorsales", token_hash=hash_token(out["ks"]),
                       permissions=PERMS_ALL)
        ks.tenants = [ClientTenantGrant(tenant_id="t-200")]
        s.add_all([kw, kr, ks])
    return out


@pytest.fixture(scope="session")
def corpus() -> dict[str, CorpusDoc]:
    return {d.key: d for d in build()}


@pytest.fixture(scope="session")
def knowledge(client: TestClient, ktokens: dict[str, str], corpus: dict[str, CorpusDoc], worker: object) -> dict[str, int]:
    """Monta as bases do cenário e indexa o corpus fictício inteiro. Devolve ids de bases e documentos."""
    from vetorml.knowledge.service import Upload, store_upload
    from vetorml.models import KnowledgeBase, KnowledgeBaseGrant

    ids: dict[str, int] = {}
    with Session(build_engine(migrator_settings())) as s, s.begin():
        glob = KnowledgeBase(scope="global", slug="politicas", name="Políticas ABrasil", created_by="cli")
        app = KnowledgeBase(scope="application", application_slug="vetorleads", slug="manuais",
                            name="Manuais", created_by="cli")
        s.add_all([glob, app])
        s.flush()
        s.add_all([KnowledgeBaseGrant(knowledge_base_id=glob.id, application_slug="vetorleads"),
                   KnowledgeBaseGrant(knowledge_base_id=app.id, application_slug="vetorleads")])
        ids["global"], ids["app"] = glob.id, app.id
        for key in ("senhas", "faturamento"):  # base global: só pela CLI/administração
            d = corpus[key]
            res = store_upload(s, glob, Upload(d.data, d.fmt, d.filename, None, key, "cli", None, {}), "cli", 3)
            ids[f"doc:{key}"] = res.document.id

    h = auth_h(ktokens["kw"], "t-100")
    r = client.post("/v1/knowledge/bases", json={"slug": "clinica", "name": "Clínica", "scope": "tenant"}, headers=h)
    assert r.status_code == 201, r.text
    ids["tenant"] = r.json()["id"]
    r = client.post("/v1/knowledge/bases", json={"slug": "privada", "name": "Privada Sales"},
                    headers=auth_h(ktokens["ks"], "t-200"))
    assert r.status_code == 201, r.text
    ids["sales"] = r.json()["id"]

    for key in ("vetorleads", "vetoros", "vetorsales", "vetorchat"):
        d = corpus[key]
        r = client.post("/v1/knowledge/documents", headers=h, files={"file": (d.filename, d.data)},
                        data={"knowledge_base_id": str(ids["app"]), "external_id": key, "source": "manual",
                              "metadata": '{"categoria": "manual"}'})
        assert r.status_code == 202, r.text
        ids[f"doc:{key}"] = r.json()["document"]["id"]
    d = corpus["clinica"]
    r = client.post("/v1/knowledge/documents", headers=h, files={"file": (d.filename, d.data)},
                    data={"knowledge_base_id": str(ids["tenant"]), "external_id": "clinica"})
    assert r.status_code == 202, r.text
    ids["doc:clinica"] = r.json()["document"]["id"]
    r = client.post("/v1/knowledge/documents", headers=auth_h(ktokens["ks"], "t-200"),
                    files={"file": ("segredo.md", "# Segredo comercial\n\nA senha do cofre da filial é 4321 e a reunião secreta ocorre às sextas-feiras.".encode())},
                    data={"knowledge_base_id": str(ids["sales"])})
    assert r.status_code == 202, r.text
    ids["doc:segredo"] = r.json()["document"]["id"]

    assert drain(worker) >= 8
    return ids
