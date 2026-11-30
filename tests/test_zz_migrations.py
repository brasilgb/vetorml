"""Roda por último: downgrade 0002 → 0001 preserva credenciais e o upgrade volta limpo (procedimento de rollback)."""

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
    _alembic("downgrade", "0001_foundation")
    with engine.connect() as c:
        assert c.execute(text("SELECT version_num FROM vetorml.alembic_version")).scalar() == "0001_foundation"
        assert c.execute(text("SELECT to_regclass('vetorml.knowledge_chunks')")).scalar() is None
        assert c.execute(text("SELECT count(*) FROM vetorml.api_clients")).scalar() == clients
    _alembic("upgrade", "head")
    with engine.connect() as c:
        assert c.execute(text("SELECT name FROM vetorml.embedding_models WHERE active")).scalar() == "multilingual-e5-small"
