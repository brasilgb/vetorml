"""Motor de classificação de intenções: catálogo (global/aplicação/tenant), regras, exemplos, versões do
classificador, resultados (sem o texto da mensagem) e feedback para curadoria futura.

Privilégios novos: só o papel da API (vetorml_api). O worker não acessa estas tabelas. Nenhum DELETE para a API:
intenções, regras e exemplos são desativados, nunca apagados. RLS como segunda barreira, como na 0002.

Revision ID: 0003_classification
Revises: 0002_knowledge
Create Date: 2026-11-30
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence
from pathlib import Path

from alembic import op

revision: str = "0003_classification"
down_revision: str | None = "0002_knowledge"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

S = "vetorml"
SEED = Path(__file__).resolve().parents[1] / "data" / "0003_intent_catalog.json"
KNOWLEDGE_PERMS = ["knowledge:read", "knowledge:write", "knowledge:manage", "knowledge:search"]
CLASSIFICATION_PERMS = ["classification:classify", "classification:read", "classification:write",
                        "classification:manage", "classification:feedback"]
# Configuração da versão 1.0.0 (limiares iniciais conservadores; calibração real fica para a homologação).
VERSION_CONFIG = {
    "engine": "1.0.0",
    "thresholds": {"primary": 0.45, "secondary": 0.40, "review_below": 0.60, "ambiguity_margin": 0.10,
                   "max_secondary": 3, "method_min_contribution": 0.15},
    "embeddings": {"model": "multilingual-e5-small", "low": 0.82, "high": 0.92, "top_n": 2},
    "method_weights": {"rules": 0.9, "keywords": 0.8, "embeddings": 0.75, "supervised": 0.8, "context": 0.35},
}


def _role(env: str, default: str) -> str:
    role = os.environ.get(env, default)
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise ValueError(f"{env} inválido")
    return role


def _exec(sql: str) -> None:
    op.get_bind().connection.driver_connection.execute(sql)


def _perm_constraint(perms: list[str]) -> str:
    arr = ",".join(f"'{p}'" for p in perms)
    return f"""
    ALTER TABLE {S}.api_clients DROP CONSTRAINT ck_api_clients_permissions;
    ALTER TABLE {S}.api_clients ADD CONSTRAINT ck_api_clients_permissions
        CHECK (permissions <@ ARRAY[{arr}]::text[]);
    """


SCOPE_SQL = "current_setting('vetorml.application', true)"
TENANT_SQL = "current_setting('vetorml.tenant_id', true)"


def upgrade() -> None:
    api = _role("VETORML_API_ROLE", "vetorml_api")
    _exec(_perm_constraint(KNOWLEDGE_PERMS + CLASSIFICATION_PERMS))
    _exec(f"""
    CREATE TABLE {S}.classifier_versions (
        id smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        name text NOT NULL CHECK (name ~ '^[a-z0-9][a-z0-9_-]{{0,63}}$'),
        version text NOT NULL CHECK (version ~ '^[0-9]+\\.[0-9]+\\.[0-9]+$'),
        kind text NOT NULL CHECK (kind IN ('ensemble','supervised')),
        config jsonb NOT NULL CHECK (jsonb_typeof(config) = 'object'),
        training_data_sha256 text CHECK (training_data_sha256 ~ '^[0-9a-f]{{64}}$'),
        metrics jsonb,
        active boolean NOT NULL DEFAULT false,
        notes text CHECK (length(notes) <= 2000),
        created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE (name, version)
    );
    CREATE UNIQUE INDEX ux_classifier_versions_active ON {S}.classifier_versions (name) WHERE active;

    CREATE TABLE {S}.intents (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        scope text NOT NULL CHECK (scope IN ('global','application','tenant')),
        application_slug varchar(64) REFERENCES {S}.applications(slug) ON DELETE RESTRICT,
        tenant_id text CHECK (tenant_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{{0,127}}$'),
        slug text NOT NULL CHECK (slug ~ '^[a-z0-9][a-z0-9_-]{{0,63}}$'),
        name text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
        category text NOT NULL CHECK (category ~ '^[a-z0-9][a-z0-9_-]{{0,63}}$'),
        description text CHECK (length(description) <= 1000),
        priority smallint NOT NULL DEFAULT 1 CHECK (priority BETWEEN 0 AND 9),
        review_always boolean NOT NULL DEFAULT false,
        channels text[] CHECK (cardinality(channels) BETWEEN 1 AND 10),
        active boolean NOT NULL DEFAULT true,
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT ck_intents_scope_owner CHECK (
            (scope = 'global' AND application_slug IS NULL AND tenant_id IS NULL) OR
            (scope = 'application' AND application_slug IS NOT NULL AND tenant_id IS NULL) OR
            (scope = 'tenant' AND application_slug IS NOT NULL AND tenant_id IS NOT NULL)),
        CONSTRAINT ck_intents_unknown_global CHECK (slug <> 'intencao_desconhecida' OR scope = 'global')
    );
    CREATE UNIQUE INDEX ux_intents_owner_slug ON {S}.intents
        (scope, coalesce(application_slug, ''), coalesce(tenant_id, ''), slug);
    CREATE INDEX ix_intents_app_tenant ON {S}.intents (application_slug, tenant_id);

    CREATE TABLE {S}.intent_rules (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        intent_id bigint NOT NULL REFERENCES {S}.intents(id) ON DELETE CASCADE,
        kind text NOT NULL CHECK (kind IN ('keyword','regex')),
        pattern text NOT NULL CHECK (length(pattern) BETWEEN 1 AND 300),
        weight real NOT NULL CHECK (weight > 0 AND weight <= 1),
        negatable boolean NOT NULL DEFAULT false,
        channels text[] CHECK (cardinality(channels) BETWEEN 1 AND 10),
        active boolean NOT NULL DEFAULT true,
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ix_intent_rules_intent ON {S}.intent_rules (intent_id) WHERE active;
    CREATE UNIQUE INDEX ux_intent_rules_pattern ON {S}.intent_rules (intent_id, kind, pattern) WHERE active;

    CREATE TABLE {S}.intent_examples (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        intent_id bigint NOT NULL REFERENCES {S}.intents(id) ON DELETE CASCADE,
        text text NOT NULL CHECK (length(text) BETWEEN 2 AND 500),
        source text NOT NULL DEFAULT 'api' CHECK (source IN ('seed','api','cli','feedback')),
        active boolean NOT NULL DEFAULT true,
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ix_intent_examples_intent ON {S}.intent_examples (intent_id) WHERE active;
    CREATE UNIQUE INDEX ux_intent_examples_text ON {S}.intent_examples (intent_id, text) WHERE active;

    -- Resultado: só hash e tamanho da mensagem, nunca o texto.
    CREATE TABLE {S}.classification_results (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        trace_id uuid NOT NULL UNIQUE,
        client_id bigint NOT NULL,
        application_slug text NOT NULL,
        tenant_id text NOT NULL,
        channel text NOT NULL,
        external_ref text CHECK (length(external_ref) <= 200),
        message_sha256 text NOT NULL CHECK (message_sha256 ~ '^[0-9a-f]{{64}}$'),
        message_chars integer NOT NULL,
        context_count smallint NOT NULL DEFAULT 0,
        primary_intent text NOT NULL,
        primary_intent_id bigint REFERENCES {S}.intents(id) ON DELETE SET NULL,
        category text NOT NULL,
        score real NOT NULL,
        secondary jsonb NOT NULL DEFAULT '[]',
        candidates jsonb NOT NULL DEFAULT '[]',
        method text NOT NULL,
        unknown boolean NOT NULL,
        needs_review boolean NOT NULL,
        review_reasons text[] NOT NULL DEFAULT '{{}}',
        degraded boolean NOT NULL DEFAULT false,
        classifier_version_id smallint NOT NULL REFERENCES {S}.classifier_versions(id),
        catalog_revision text NOT NULL,
        duration_ms double precision NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ix_class_results_scope ON {S}.classification_results (application_slug, tenant_id, created_at);
    CREATE INDEX ix_class_results_review ON {S}.classification_results (application_slug, tenant_id, created_at)
        WHERE needs_review;

    -- Feedback para curadoria futura. O texto só é guardado se a aplicação enviar explicitamente (opt-in).
    CREATE TABLE {S}.classification_feedback (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        result_id bigint NOT NULL REFERENCES {S}.classification_results(id) ON DELETE CASCADE,
        client_id bigint NOT NULL,
        application_slug text NOT NULL,
        tenant_id text NOT NULL,
        is_correct boolean NOT NULL,
        correct_intents text[] NOT NULL DEFAULT '{{}}' CHECK (cardinality(correct_intents) <= 5),
        comment text CHECK (length(comment) <= 500),
        message_text text CHECK (length(message_text) <= 2000),
        status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')),
        reviewed_by text,
        reviewed_at timestamptz,
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ix_class_feedback_result ON {S}.classification_feedback (result_id);
    CREATE INDEX ix_class_feedback_pending ON {S}.classification_feedback (application_slug, tenant_id, created_at)
        WHERE status = 'pending';

    -- ---------------------------------------------------------------- Row-Level Security
    ALTER TABLE {S}.intents ENABLE ROW LEVEL SECURITY;
    CREATE POLICY api_intents ON {S}.intents TO {api}
        USING (scope = 'global' OR (application_slug = {SCOPE_SQL}
                                    AND (scope = 'application' OR tenant_id = {TENANT_SQL})))
        WITH CHECK (scope <> 'global' AND application_slug = {SCOPE_SQL}
                    AND (scope = 'application' OR tenant_id = {TENANT_SQL}));
    """)
    for table in ("intent_rules", "intent_examples"):
        # O subselect em intents passa pela política acima (mesmo papel): só enxerga regras de intenções visíveis.
        _exec(f"""
        ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY api_scope ON {S}.{table} TO {api}
            USING (EXISTS (SELECT 1 FROM {S}.intents i WHERE i.id = intent_id))
            WITH CHECK (EXISTS (SELECT 1 FROM {S}.intents i WHERE i.id = intent_id AND i.scope <> 'global'
                                AND i.application_slug = {SCOPE_SQL}
                                AND (i.scope = 'application' OR i.tenant_id = {TENANT_SQL})));
        """)
    for table in ("classification_results", "classification_feedback"):
        _exec(f"""
        ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY api_scope ON {S}.{table} TO {api}
            USING (application_slug = {SCOPE_SQL} AND tenant_id = {TENANT_SQL})
            WITH CHECK (application_slug = {SCOPE_SQL} AND tenant_id = {TENANT_SQL});
        """)

    # ---------------------------------------------------------------- privilégios mínimos (só a API)
    _exec(f"""
    GRANT SELECT ON {S}.classifier_versions TO {api};
    GRANT SELECT, INSERT ON {S}.intents, {S}.intent_rules, {S}.intent_examples TO {api};
    GRANT UPDATE (name, category, description, priority, review_always, channels, active, updated_at)
        ON {S}.intents TO {api};
    GRANT UPDATE (active) ON {S}.intent_rules, {S}.intent_examples TO {api};
    GRANT SELECT, INSERT ON {S}.classification_results, {S}.classification_feedback TO {api};
    """)

    _seed()


def _seed() -> None:
    conn = op.get_bind()
    data = json.loads(SEED.read_text(encoding="utf-8"))
    conn.exec_driver_sql(
        f"INSERT INTO {S}.classifier_versions (name, version, kind, config, active, notes) "
        "VALUES ('vetorml-intent', '1.0.0', 'ensemble', %s::jsonb, true, %s)",
        (json.dumps(VERSION_CONFIG), "Regras + palavras-chave + embeddings (multilingual-e5-small). VETORML-03."))
    for item in data["intents"]:
        intent_id = conn.exec_driver_sql(
            f"INSERT INTO {S}.intents (scope, slug, name, category, description, priority, review_always, created_by) "
            "VALUES ('global', %s, %s, %s, %s, %s, %s, 'migration') RETURNING id",
            (item["slug"], item["name"], item["category"], item["description"], item["priority"],
             item.get("review_always", False))).scalar()
        for kind, key in (("keyword", "keywords"), ("regex", "patterns")):
            for rule in item[key]:
                conn.exec_driver_sql(
                    f"INSERT INTO {S}.intent_rules (intent_id, kind, pattern, weight, negatable, created_by) "
                    "VALUES (%s, %s, %s, %s, %s, 'migration')",
                    (intent_id, kind, rule["pattern"], rule["weight"], rule.get("negatable", False)))
        for text in item["examples"]:
            conn.exec_driver_sql(
                f"INSERT INTO {S}.intent_examples (intent_id, text, source, created_by) "
                "VALUES (%s, %s, 'seed', 'migration')", (intent_id, text))


def downgrade() -> None:
    _exec(f"""
    DROP TABLE IF EXISTS {S}.classification_feedback, {S}.classification_results, {S}.intent_examples,
        {S}.intent_rules, {S}.intents, {S}.classifier_versions CASCADE;
    UPDATE {S}.api_clients SET permissions = ARRAY(
        SELECT p FROM unnest(permissions) p WHERE p NOT LIKE 'classification:%');
    """)
    _exec(_perm_constraint(KNOWLEDGE_PERMS))
