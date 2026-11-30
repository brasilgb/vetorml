from __future__ import annotations

from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Connection, Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from vetorml.config import Settings, get_settings


def build_engine(settings: Settings, application_name: str = "vetorml-api") -> Engine:
    return create_engine(
        settings.database_url(),
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout_s,
        connect_args={
            "connect_timeout": settings.db_connect_timeout_s,
            "application_name": application_name,
            "options": f"-c statement_timeout={settings.db_statement_timeout_ms}",
        },
    )


@lru_cache
def get_engine() -> Engine:
    return build_engine(get_settings())


@lru_cache
def _session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False)


def get_session() -> Iterator[Session]:
    with _session_factory()() as session:
        yield session


# ---------------------------------------------------------------- escopo para Row-Level Security

_SET_SCOPE = text("SELECT set_config('vetorml.application', :a, true), set_config('vetorml.tenant_id', :t, true)")


@event.listens_for(Session, "after_begin")
def _apply_rls_scope(session: Session, _transaction: object, connection: Connection) -> None:
    scope = session.info.get("rls_scope")
    if scope is not None:
        connection.execute(_SET_SCOPE, {"a": scope[0], "t": scope[1]})


def bind_scope(session: Session, application: str, tenant_id: str) -> None:
    """Fixa aplicação/tenant em cada transação desta sessão (set_config local). Sem isso, o RLS não libera linhas."""
    session.info["rls_scope"] = (application, tenant_id)
    if session.in_transaction():
        session.execute(_SET_SCOPE, {"a": application, "t": tenant_id})
