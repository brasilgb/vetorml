from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from vetorml.auth import Principal, require_scope

router = APIRouter(prefix="/v1", tags=["auth"])

_ERRORS = {
    401: {"description": "Credencial ausente ou inválida."},
    403: {"description": "Aplicação ou tenant fora da concessão da credencial."},
}


class ScopeOut(BaseModel):
    allowed: bool
    client: str
    application: str
    tenant_id: str


@router.get("/applications/{application}/tenants/{tenant_id}/scope", response_model=ScopeOut, responses=_ERRORS)
def check_scope(
    application: str,
    tenant_id: str,
    principal: Annotated[Principal, Depends(require_scope)],
) -> ScopeOut:
    """Confirma que a credencial pode operar no escopo aplicação/tenant pedido."""
    return ScopeOut(allowed=True, client=principal.client_name, application=application, tenant_id=tenant_id)
