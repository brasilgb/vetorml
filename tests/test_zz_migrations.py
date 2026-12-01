"""Roda por último: downgrade 0004 → 0003 → 0002 → 0001 preserva credenciais e o upgrade volta limpo (rollback)."""

from __future__ import annotations

import os
import subprocess

from tests.conftest import ROOT, build_engine, migrator_settings
from sqlalchemy import text


def _alembic(*args: str) -> None:
    env = {**os.environ, "VETORML_DB_USER": "vetorml_migrator",
           "VETORML_DB_PASSWORD_FILE": os.environ["VETORML_TEST_MIGRATOR_PASSWORD_FILE"]}
    subprocess.run(["alembic", *args], cwd=ROOT, env=env, check=True)


def test_downgrade_and_upgrade_roundtrip(knowledge: dict[str, int]) -> None:
    engine = build_engine(migrator_settings())
    with engine.connect() as c:
        clients = c.execute(text("SELECT count(*) FROM vetorml.api_clients")).scalar()
    _alembic("downgrade", "0003_classification")
    with engine.connect() as c:
        assert c.execute(text("SELECT to_regclass('vetorml.decisions')")).scalar() is None
        assert c.execute(text("SELECT to_regclass('vetorml.intents')")).scalar() is not None
        assert c.execute(text("SELECT count(*) FROM vetorml.api_clients "
                              "WHERE array_to_string(permissions, ',') LIKE '%decisions:%'")).scalar() == 0
    _alembic("downgrade", "0002_knowledge")
    with engine.connect() as c:
        assert c.execute(text("SELECT to_regclass('vetorml.intents')")).scalar() is None
        assert c.execute(text("SELECT to_regclass('vetorml.knowledge_chunks')")).scalar() is not None
        assert c.execute(text("SELECT count(*) FROM vetorml.api_clients "
                              "WHERE array_to_string(permissions, ',') LIKE '%classification:%'")).scalar() == 0
    _alembic("downgrade", "0001_foundation")
    with engine.connect() as c:
        assert c.execute(text("SELECT version_num FROM vetorml.alembic_version")).scalar() == "0001_foundation"
        assert c.execute(text("SELECT to_regclass('vetorml.knowledge_chunks')")).scalar() is None
        assert c.execute(text("SELECT count(*) FROM vetorml.api_clients")).scalar() == clients
    _alembic("upgrade", "head")
    with engine.connect() as c:
        assert c.execute(text("SELECT name FROM vetorml.embedding_models WHERE active")).scalar() == "multilingual-e5-small"
        assert c.execute(text("SELECT count(*) FROM vetorml.intents WHERE scope = 'global'")).scalar() == 16
        assert c.execute(text("SELECT version FROM vetorml.classifier_versions WHERE active")).scalar() == "1.0.0"
        assert c.scalar(text("SELECT version_num FROM vetorml.alembic_version")) == "0007_knowledge_source_version"
