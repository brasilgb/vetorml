from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from collections.abc import Callable

from fastapi import Depends, Header, HTTPException, Path, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from vetorml.db import bind_scope, get_session
from vetorml.models import ApiClient
from vetorml.security import TOKEN_PREFIX, hash_token

_bearer = HTTPBearer(auto_error=False)

SLUG_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"
TENANT_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$"


@dataclass(frozen=True, slots=True)
class Principal:
    client_id: int
    client_name: str
    application: str
    tenants: frozenset[str]
    permissions: frozenset[str] = frozenset()


PERMISSIONS = (
    "knowledge:read", "knowledge:write", "knowledge:manage", "knowledge:search",
    "classification:classify", "classification:read", "classification:write", "classification:manage",
    "classification:feedback",
    "decisions:evaluate", "decisions:read", "decisions:feedback", "decisions:manage",
    "decisions:manage_application",
)


@dataclass(frozen=True, slots=True)
class Scope:
    """Credencial autenticada + tenant autorizado para esta requisição."""

    principal: Principal
    tenant_id: str

    @property
    def application(self) -> str:
        return self.principal.application

    def can(self, permission: str) -> bool:
        return permission in self.principal.permissions


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Credencial ausente ou inválida.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_principal(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    session: Annotated[Session, Depends(get_session)],
) -> Principal:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized()
    token = credentials.credentials
    if not token.startswith(TOKEN_PREFIX) or len(token) > 200:
        raise _unauthorized()

    client = session.scalar(
        select(ApiClient).where(ApiClient.token_hash == hash_token(token), ApiClient.active.is_(True))
    )
    if client is None:
        raise _unauthorized()

    principal = Principal(
        client_id=client.id,
        client_name=client.name,
        application=client.application_slug,
        tenants=frozenset(grant.tenant_id for grant in client.tenants),
        permissions=frozenset(client.permissions or ()),
    )
    request.state.client_name = principal.client_name
    return principal


def require_scope(
    principal: Annotated[Principal, Depends(get_principal)],
    application: Annotated[str, Path(pattern=SLUG_PATTERN)],
    tenant_id: Annotated[str, Path(pattern=TENANT_PATTERN)],
) -> Principal:
    """Autoriza o escopo pedido na rota contra a concessão guardada no servidor."""
    if application != principal.application or tenant_id not in principal.tenants:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Escopo fora da concessão desta credencial.")
    return principal


def require_permission(permission: str) -> Callable[..., Scope]:
    """Dependência das rotas /v1/knowledge: exige a permissão e um tenant concedido (cabeçalho X-Tenant-ID).

    Também fixa o escopo na sessão do banco, ativando o Row-Level Security como segunda barreira.
    """

    def dependency(
        request: Request,
        principal: Annotated[Principal, Depends(get_principal)],
        session: Annotated[Session, Depends(get_session)],
        x_tenant_id: Annotated[str, Header(pattern=TENANT_PATTERN, description="Tenant em nome do qual a chamada é feita.")],
    ) -> Scope:
        if x_tenant_id not in principal.tenants:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Tenant fora da concessão desta credencial.")
        if permission not in principal.permissions:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Permissão necessária: {permission}.")
        from vetorml.ratelimit import enforce  # import local evita ciclo

        enforce(principal.client_id, permission)
        bind_scope(session, principal.application, x_tenant_id)
        request.state.tenant_id = x_tenant_id
        return Scope(principal=principal, tenant_id=x_tenant_id)

    return dependency
