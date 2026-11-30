from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError, TimeoutError as DatabaseTimeout

from vetorml import __version__
from vetorml.api import classification, decisions, health, knowledge, scope
from vetorml.config import get_settings
from vetorml.knowledge.search import load_provider
from vetorml.logging import configure_logging, request_id_var

_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
access_logger = logging.getLogger("vetorml.access")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    if settings.preload_model:
        # Carrega o modelo em segundo plano: o processo fica saudável na hora e a primeira busca não paga a carga.
        def warm() -> None:
            try:
                load_provider(settings)
                logging.getLogger("vetorml.embeddings").info("modelo carregado")
            except Exception as exc:  # noqa: BLE001
                logging.getLogger("vetorml.embeddings").error(
                    "falha ao carregar modelo", extra={"fields": {"error_type": type(exc).__name__}})

        threading.Thread(target=warm, name="model-warmup", daemon=True).start()
    yield


def create_app() -> FastAPI:
    configure_logging(get_settings().log_level)
    app = FastAPI(
        lifespan=lifespan,
        title="VetorML",
        version=__version__,
        description="API privada de inteligência compartilhada da ABrasilSistemas.",
        docs_url=None,
        redoc_url=None,
    )

    upload_limit = get_settings().max_upload_bytes + 256 * 1024

    @app.exception_handler(OperationalError)
    @app.exception_handler(DatabaseTimeout)
    async def database_unavailable(_request: Request, exc: Exception) -> JSONResponse:
        access_logger.warning("banco indisponível", extra={"fields": {"error_type": type(exc).__name__}})
        return JSONResponse(status_code=503, content={"detail": "Banco temporariamente indisponível."})

    @app.middleware("http")
    async def body_limit(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        """Recusa corpos grandes antes de ler: uploads até o limite configurado, demais rotas até 64 KB."""
        if request.method in ("POST", "PUT", "PATCH"):
            limit = upload_limit if request.url.path == "/v1/knowledge/documents" else 64 * 1024
            length = request.headers.get("content-length")
            if length is None:
                if "transfer-encoding" in request.headers:  # corpo sem tamanho declarado
                    return JSONResponse(status_code=411, content={"detail": "Content-Length obrigatório."})
            elif not length.isdigit() or int(length) > limit:
                return JSONResponse(status_code=413, content={"detail": "Corpo da requisição acima do limite."})
        return await call_next(request)

    @app.middleware("http")
    async def correlation(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        incoming = request.headers.get("x-request-id", "")
        request_id = incoming if _REQUEST_ID.match(incoming) else uuid.uuid4().hex
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            access_logger.info(
                "request",
                extra={
                    "fields": {
                        "method": request.method,
                        "route": getattr(request.scope.get("route"), "path", None),
                        "status": status_code,
                        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    }
                },
            )
            request_id_var.reset(token)

    app.include_router(health.router)
    app.include_router(scope.router)
    app.include_router(knowledge.router)
    app.include_router(classification.router)
    app.include_router(decisions.router)
    return app


app = create_app()
