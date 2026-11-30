"""Limite de requisições por credencial (token bucket em memória, por processo da API).

A API roda com um único processo uvicorn (VETORML_API_WORKERS=1), então o limite é efetivo. Com mais processos,
o limite passa a valer por processo; para isso seria preciso um armazenamento compartilhado.
"""

from __future__ import annotations

import threading
import time

from fastapi import HTTPException, status

from vetorml.config import get_settings

_lock = threading.Lock()
_buckets: dict[tuple[int, str], tuple[float, float]] = {}


def _limit_for(permission: str) -> tuple[str, int]:
    s = get_settings()
    if permission == "knowledge:search":
        return "search", s.rate_search_per_min
    if permission in ("classification:classify", "decisions:evaluate"):
        return "classify", s.rate_classify_per_min
    if permission.endswith((":write", ":manage", ":feedback")):
        return "write", s.rate_write_per_min
    return "read", s.rate_read_per_min


def enforce(client_id: int, permission: str) -> None:
    group, per_min = _limit_for(permission)
    rate = per_min / 60.0
    now = time.monotonic()
    with _lock:
        tokens, last = _buckets.get((client_id, group), (float(per_min), now))
        tokens = min(float(per_min), tokens + (now - last) * rate)
        if tokens < 1.0:
            retry = max(1, int((1.0 - tokens) / rate) + 1)
            _buckets[(client_id, group)] = (tokens, now)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Limite de requisições excedido.",
                headers={"Retry-After": str(retry)},
            )
        _buckets[(client_id, group)] = (tokens - 1.0, now)


def reset() -> None:
    with _lock:
        _buckets.clear()
