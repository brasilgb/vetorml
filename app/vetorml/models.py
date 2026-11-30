from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, MetaData, String, Text, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

SCHEMA = "vetorml"


class Base(DeclarativeBase):
    metadata = MetaData(schema=SCHEMA)


class Application(Base):
    """Aplicação consumidora (ex.: vetorleads)."""

    __tablename__ = "applications"

    slug: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ApiClient(Base):
    """Credencial de uma aplicação. Só o SHA-256 do token é guardado."""

    __tablename__ = "api_clients"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    application_slug: Mapped[str] = mapped_column(ForeignKey("applications.slug", ondelete="RESTRICT"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    tenants: Mapped[list[ClientTenantGrant]] = relationship(lazy="selectin", cascade="all, delete-orphan")


class ClientTenantGrant(Base):
    """Tenant que uma credencial pode acessar dentro da sua aplicação."""

    __tablename__ = "client_tenant_grants"

    client_id: Mapped[int] = mapped_column(ForeignKey("api_clients.id", ondelete="CASCADE"), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text, primary_key=True)
