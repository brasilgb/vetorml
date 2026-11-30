"""Fundação: aplicações, credenciais e concessões de tenant.

Revision ID: 0001_foundation
Revises:
Create Date: 2026-11-30
"""
from __future__ import annotations

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_foundation"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "vetorml"


def _api_role() -> str:
    role = os.environ.get("VETORML_API_ROLE", "vetorml_api")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise ValueError("VETORML_API_ROLE inválido")
    return role


def upgrade() -> None:
    op.create_table(
        "applications",
        sa.Column("slug", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("slug ~ '^[a-z0-9][a-z0-9_-]{0,63}$'", name="ck_applications_slug"),
        schema=SCHEMA,
    )
    op.create_table(
        "api_clients",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column(
            "application_slug",
            sa.String(64),
            sa.ForeignKey(f"{SCHEMA}.applications.slug", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("active", sa.Boolean, server_default=sa.true(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("token_hash ~ '^[0-9a-f]{64}$'", name="ck_api_clients_token_hash"),
        schema=SCHEMA,
    )
    op.create_index("ix_api_clients_application_slug", "api_clients", ["application_slug"], schema=SCHEMA)
    op.create_table(
        "client_tenant_grants",
        sa.Column(
            "client_id",
            sa.BigInteger,
            sa.ForeignKey(f"{SCHEMA}.api_clients.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("tenant_id", sa.Text, primary_key=True),
        sa.CheckConstraint("tenant_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'", name="ck_grants_tenant_id"),
        schema=SCHEMA,
    )

    role = _api_role()
    # A API só lê: autentica e confere concessões. Escrita fica com a credencial de migração/administração.
    op.execute(
        f"GRANT SELECT ON {SCHEMA}.applications, {SCHEMA}.api_clients, "
        f"{SCHEMA}.client_tenant_grants, {SCHEMA}.alembic_version TO {role}"
    )


def downgrade() -> None:
    op.drop_table("client_tenant_grants", schema=SCHEMA)
    op.drop_index("ix_api_clients_application_slug", table_name="api_clients", schema=SCHEMA)
    op.drop_table("api_clients", schema=SCHEMA)
    op.drop_table("applications", schema=SCHEMA)
