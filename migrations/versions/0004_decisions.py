"""Motor central de decisões e respostas híbridas.

Revision ID: 0004_decisions
Revises: 0003_classification
"""
from __future__ import annotations

import os
import re

from alembic import op

revision = "0004_decisions"
down_revision = "0003_classification"
branch_labels = None
depends_on = None

S = "vetorml"
PERMISSIONS = (
    "knowledge:read", "knowledge:write", "knowledge:manage", "knowledge:search",
    "classification:classify", "classification:read", "classification:write",
    "classification:manage", "classification:feedback",
)
DECISION_PERMISSIONS = (
    "decisions:evaluate", "decisions:read", "decisions:feedback", "decisions:manage",
    "decisions:manage_application",
)
APP = "current_setting('vetorml.application', true)"
TENANT = "current_setting('vetorml.tenant_id', true)"
SCOPED = f"application_slug = {APP} AND tenant_id = {TENANT}"


def execute(sql: str) -> None:
    op.get_bind().connection.driver_connection.execute(sql)


def permissions(values: tuple[str, ...]) -> None:
    allowed = ", ".join(f"'{value}'" for value in values)
    execute(f"""
        ALTER TABLE {S}.api_clients DROP CONSTRAINT ck_api_clients_permissions;
        ALTER TABLE {S}.api_clients ADD CONSTRAINT ck_api_clients_permissions
            CHECK (permissions <@ ARRAY[{allowed}]::text[]);
    """)


def upgrade() -> None:
    api = os.environ.get("VETORML_API_ROLE", "vetorml_api")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", api):
        raise ValueError("VETORML_API_ROLE inválido")
    permissions(PERMISSIONS + DECISION_PERMISSIONS)
    for table in ("decision_policies", "decision_templates"):
        execute(f"""
        CREATE TABLE {S}.{table} (
            application_slug text NOT NULL DEFAULT '',
            tenant_id text NOT NULL DEFAULT '',
            slug text NOT NULL CHECK (slug ~ '^[a-z0-9][a-z0-9_-]{{0,63}}$'),
            version integer NOT NULL CHECK (version > 0),
            priority integer NOT NULL DEFAULT 0,
            active boolean NOT NULL DEFAULT true,
            config jsonb NOT NULL CHECK (jsonb_typeof(config) = 'object'),
            created_by bigint REFERENCES {S}.api_clients(id) ON DELETE SET NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            CHECK (application_slug <> '' OR tenant_id = ''),
            PRIMARY KEY (application_slug, tenant_id, slug, version)
        );
        ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY scoped_read ON {S}.{table} FOR SELECT TO {api}
            USING (application_slug = '' OR
                   (application_slug = {APP} AND tenant_id IN ('', {TENANT})));
        CREATE POLICY scoped_insert ON {S}.{table} FOR INSERT TO {api}
            WITH CHECK (application_slug <> '' AND application_slug = {APP} AND tenant_id IN ('', {TENANT}));
        GRANT SELECT, INSERT ON {S}.{table} TO {api};
        """)
    execute(f"""
    CREATE TABLE {S}.decision_engine_versions (
        version text PRIMARY KEY,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    INSERT INTO {S}.decision_engine_versions (version) VALUES ('1.0.0');
    CREATE TABLE {S}.decision_actions (
        slug text PRIMARY KEY CHECK (slug ~ '^[a-z0-9][a-z0-9_-]{{0,63}}$'),
        active boolean NOT NULL DEFAULT true
    );
    INSERT INTO {S}.decision_actions (slug) VALUES
        ('create_lead'), ('route_support'), ('lookup_product'), ('request_quote'),
        ('request_booking'), ('mark_promotion'), ('suggest_archive'), ('request_review');
    CREATE TABLE {S}.decisions (
        trace_id uuid PRIMARY KEY,
        application_slug text NOT NULL,
        tenant_id text NOT NULL,
        client_id bigint REFERENCES {S}.api_clients(id) ON DELETE SET NULL,
        idempotency_key text,
        request_fingerprint text NOT NULL,
        engine_version text NOT NULL REFERENCES {S}.decision_engine_versions(version),
        classification_trace_id uuid NOT NULL REFERENCES {S}.classification_results(trace_id),
        outcome jsonb NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE (application_slug, tenant_id, idempotency_key),
        UNIQUE (application_slug, tenant_id, trace_id)
    );
    CREATE TABLE {S}.decision_provider_usage (
        application_slug text NOT NULL,
        tenant_id text NOT NULL,
        trace_id uuid PRIMARY KEY,
        provider text NOT NULL,
        status text NOT NULL CHECK (status IN ('unavailable','invalid','timeout','failure','ok')),
        estimated_input_tokens integer NOT NULL CHECK (estimated_input_tokens >= 0),
        output_tokens integer CHECK (output_tokens >= 0),
        FOREIGN KEY (application_slug, tenant_id, trace_id)
            REFERENCES {S}.decisions(application_slug, tenant_id, trace_id) ON DELETE CASCADE
    );
    CREATE TABLE {S}.decision_feedback (
        feedback_id uuid PRIMARY KEY,
        application_slug text NOT NULL,
        tenant_id text NOT NULL,
        trace_id uuid NOT NULL,
        client_id bigint REFERENCES {S}.api_clients(id) ON DELETE SET NULL,
        rating text NOT NULL CHECK (rating IN ('helpful','unhelpful','incorrect','escalation_needed')),
        created_at timestamptz NOT NULL DEFAULT now(),
        FOREIGN KEY (application_slug, tenant_id, trace_id)
            REFERENCES {S}.decisions(application_slug, tenant_id, trace_id) ON DELETE CASCADE
    );
    CREATE INDEX ix_decision_feedback_trace ON {S}.decision_feedback (application_slug, tenant_id, trace_id);
    GRANT SELECT ON {S}.decision_engine_versions, {S}.decision_actions TO {api};
    """)
    for table in ("decisions", "decision_feedback", "decision_provider_usage"):
        execute(f"""
        ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY scoped ON {S}.{table} TO {api} USING ({SCOPED}) WITH CHECK ({SCOPED});
        GRANT INSERT ON {S}.{table} TO {api};
        """)
    execute(f"""
    CREATE POLICY matching_classification ON {S}.decisions AS RESTRICTIVE FOR INSERT TO {api}
        WITH CHECK (EXISTS (
            SELECT 1 FROM {S}.classification_results c
            WHERE c.trace_id = classification_trace_id AND c.application_slug = {APP} AND c.tenant_id = {TENANT}
        ));
    GRANT SELECT ON {S}.decisions TO {api};
    """)


def downgrade() -> None:
    execute(f"""
        DROP TABLE {S}.decision_provider_usage, {S}.decision_feedback, {S}.decisions,
                   {S}.decision_actions, {S}.decision_engine_versions, {S}.decision_templates, {S}.decision_policies;
        UPDATE {S}.api_clients SET permissions = ARRAY(
            SELECT p FROM unnest(permissions) p WHERE p NOT LIKE 'decisions:%');
    """)
    permissions(PERMISSIONS)
