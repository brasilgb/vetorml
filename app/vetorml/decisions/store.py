from __future__ import annotations

from typing import Literal

from sqlalchemy import text
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session

from vetorml.auth import Scope

Resource = Literal["policies", "templates"]


def scope_values(scope: Scope) -> dict:
    return {"app": scope.application, "tenant": scope.tenant_id, "client": scope.principal.client_id}


def configurations(session: Session, scope: Scope, resource: Resource, *, include_inactive: bool = False) -> list[RowMapping]:
    table = {"policies": "decision_policies", "templates": "decision_templates"}[resource]
    return list(session.execute(text(f"""
        SELECT * FROM (
            SELECT DISTINCT ON (application_slug, tenant_id, slug)
                application_slug, tenant_id, slug, version, priority, active, config
            FROM vetorml.{table}
            WHERE application_slug = '' OR (application_slug = :app AND tenant_id IN ('', :tenant))
            ORDER BY application_slug, tenant_id, slug, version DESC
        ) latest
        WHERE active OR :include_inactive
        ORDER BY (tenant_id <> '') DESC, (application_slug <> '') DESC, priority DESC, slug
    """), {**scope_values(scope), "include_inactive": include_inactive}).mappings())


def lock(session: Session, application: str, tenant: str, namespace: str, key: str) -> None:
    session.execute(text("""
        SELECT pg_advisory_xact_lock(hashtextextended(
            jsonb_build_array(CAST(:app AS text), CAST(:tenant AS text),
                              CAST(:namespace AS text), CAST(:key AS text))::text, 0))
    """), {"app": application, "tenant": tenant, "namespace": namespace, "key": key})


def replay(session: Session, scope: Scope, key: str) -> RowMapping | None:
    lock(session, scope.application, scope.tenant_id, "evaluate", key)
    return session.execute(text("""
        SELECT request_fingerprint, outcome FROM vetorml.decisions
        WHERE application_slug = :app AND tenant_id = :tenant AND idempotency_key = :key
    """), {**scope_values(scope), "key": key}).mappings().one_or_none()


def append_config(session: Session, scope: Scope, resource: Resource, slug: str, tenant: str,
                  priority: int, active: bool, config_json: str) -> int:
    table = {"policies": "decision_policies", "templates": "decision_templates"}[resource]
    lock(session, scope.application, tenant, resource, slug)
    return session.execute(text(f"""
        INSERT INTO vetorml.{table} (application_slug, tenant_id, slug, version, priority, active, config, created_by)
        SELECT :app, :tenant, :slug, COALESCE(max(version), 0) + 1, :priority, :active,
               CAST(:config AS jsonb), :client
        FROM vetorml.{table} WHERE application_slug = :app AND tenant_id = :tenant AND slug = :slug
        RETURNING version
    """), {**scope_values(scope), "tenant": tenant, "slug": slug, "priority": priority,
           "active": active, "config": config_json}).scalar_one()
