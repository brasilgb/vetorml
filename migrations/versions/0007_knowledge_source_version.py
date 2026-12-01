"""Versão de origem dos documentos: sincronização ordenada a partir das aplicações (VETORML-11).

A aplicação de origem (fonte oficial, ex.: MySQL do VetorLeads) envia um número monotônico por evento. O VetorML
recusa (409) envio ou exclusão com versão anterior à já aplicada ao mesmo external_id, inclusive a de um documento
já excluído, para que um evento atrasado nunca restaure conteúdo antigo.

Revision ID: 0007_knowledge_source_version
Revises: 0006_message_correlation
"""
from __future__ import annotations

import os
import re

from alembic import op

revision = "0007_knowledge_source_version"
down_revision = "0006_message_correlation"
branch_labels = None
depends_on = None

S = "vetorml"


def execute(sql: str) -> None:
    op.get_bind().connection.driver_connection.execute(sql)


def _api_role() -> str:
    api = os.environ.get("VETORML_API_ROLE", "vetorml_api")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", api):
        raise ValueError("VETORML_API_ROLE inválido")
    return api


def upgrade() -> None:
    api = _api_role()
    execute(f"""
    ALTER TABLE {S}.knowledge_documents
        ADD COLUMN source_version bigint CHECK (source_version >= 0);
    -- Inclui documentos excluídos: a última versão aplicada a um external_id vale também após a exclusão.
    CREATE INDEX ix_docs_external_source ON {S}.knowledge_documents (knowledge_base_id, external_id, source_version)
        WHERE external_id IS NOT NULL;
    GRANT UPDATE (source_version) ON {S}.knowledge_documents TO {api};
    """)


def downgrade() -> None:
    api = _api_role()
    execute(f"""
    REVOKE UPDATE (source_version) ON {S}.knowledge_documents FROM {api};
    DROP INDEX {S}.ix_docs_external_source;
    ALTER TABLE {S}.knowledge_documents DROP COLUMN source_version;
    """)
