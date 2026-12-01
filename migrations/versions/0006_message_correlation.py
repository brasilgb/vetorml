"""Correlação por mensagem: sinais humanos implícitos idempotentes e referência opaca da conversa (VETORML-09.2).

Reutiliza decision_feedback: uma linha é avaliação explícita (rating) ou sinal implícito (signal), nunca os dois.
O event_key do consumidor torna reenvios e entregas concorrentes idempotentes; occurred_at preserva a ordem real.

Revision ID: 0006_message_correlation
Revises: 0005_supervised_feedback
"""
from __future__ import annotations

import os
import re

from alembic import op

revision = "0006_message_correlation"
down_revision = "0005_supervised_feedback"
branch_labels = None
depends_on = None

S = "vetorml"
SIGNALS = ("folder_spam", "folder_not_spam", "folder_deleted", "folder_restored")


def execute(sql: str) -> None:
    op.get_bind().connection.driver_connection.execute(sql)


def upgrade() -> None:
    api = os.environ.get("VETORML_API_ROLE", "vetorml_api")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", api):
        raise ValueError("VETORML_API_ROLE inválido")
    signals = ", ".join(f"'{signal}'" for signal in SIGNALS)
    execute(f"""
    ALTER TABLE {S}.decisions
        ADD COLUMN conversation_ref text CHECK (conversation_ref ~ '^[0-9a-f]{{64}}$');
    CREATE INDEX ix_decisions_conversation ON {S}.decisions (application_slug, tenant_id, conversation_ref)
        WHERE conversation_ref IS NOT NULL;
    ALTER TABLE {S}.decision_feedback
        ALTER COLUMN rating DROP NOT NULL,
        ADD COLUMN signal text CHECK (signal IN ({signals})),
        ADD COLUMN event_key text CHECK (event_key ~ '^[A-Za-z0-9:_-]{{16,128}}$'),
        ADD COLUMN occurred_at timestamptz,
        ADD CONSTRAINT ck_decision_feedback_kind CHECK ((rating IS NULL) <> (signal IS NULL)),
        ADD CONSTRAINT ck_decision_feedback_signal_event CHECK (signal IS NULL OR (event_key IS NOT NULL AND occurred_at IS NOT NULL)),
        ADD CONSTRAINT uq_decision_feedback_event UNIQUE (application_slug, tenant_id, event_key);
    -- Reenvio idempotente: a API confere o evento já gravado no próprio escopo (RLS "scoped").
    GRANT SELECT ON {S}.decision_feedback TO {api};
    """)


def downgrade() -> None:
    api = os.environ.get("VETORML_API_ROLE", "vetorml_api")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", api):
        raise ValueError("VETORML_API_ROLE inválido")
    execute(f"""
    REVOKE SELECT ON {S}.decision_feedback FROM {api};
    DELETE FROM {S}.decision_feedback WHERE rating IS NULL;
    ALTER TABLE {S}.decision_feedback
        DROP CONSTRAINT uq_decision_feedback_event,
        DROP CONSTRAINT ck_decision_feedback_signal_event,
        DROP CONSTRAINT ck_decision_feedback_kind,
        DROP COLUMN occurred_at, DROP COLUMN event_key, DROP COLUMN signal,
        ALTER COLUMN rating SET NOT NULL;
    DROP INDEX {S}.ix_decisions_conversation;
    ALTER TABLE {S}.decisions DROP COLUMN conversation_ref;
    """)
