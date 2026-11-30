from __future__ import annotations

import logging

from fastapi import APIRouter, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text

from vetorml.db import get_engine

router = APIRouter(tags=["health"])
logger = logging.getLogger("vetorml.health")


class HealthOut(BaseModel):
    status: str


class ReadyOut(BaseModel):
    status: str
    schema_revision: str | None = None


@router.get("/health", response_model=HealthOut)
def health() -> HealthOut:
    """Verifica só o processo; não toca no banco."""
    return HealthOut(status="ok")


@router.get(
    "/ready",
    response_model=ReadyOut,
    responses={503: {"model": ReadyOut, "description": "Banco indisponível ou pgvector inoperante."}},
)
def ready() -> ReadyOut | JSONResponse:
    """Valida a conexão com a credencial da API, uma distância vetorial real e a revisão do schema."""
    try:
        with get_engine().connect() as conn:
            distance = conn.execute(text("SELECT '[1,2,3]'::vector <-> '[1,2,4]'::vector")).scalar_one()
            revision = conn.execute(text("SELECT version_num FROM vetorml.alembic_version")).scalar_one_or_none()
        if abs(float(distance) - 1.0) > 1e-6:
            raise RuntimeError("pgvector devolveu distância inesperada")
    except Exception as exc:  # noqa: BLE001 - qualquer falha deixa o serviço não pronto
        logger.warning("readiness falhou", extra={"fields": {"error_type": type(exc).__name__}})
        return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content={"status": "unavailable"})
    return ReadyOut(status="ready", schema_revision=revision)
