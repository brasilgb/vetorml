from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import BoundedSemaphore
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from vetorml.decisions.engine import Reference


class Generated(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=2000)
    chunk_ids: list[int] = Field(min_length=1, max_length=5)
    output_tokens: int = Field(ge=0)


class GenerativeProvider(Protocol):
    def available(self) -> bool: ...

    def compose(self, references: list[Reference], *, timeout_s: float, max_tokens: int) -> dict: ...


class SimulatedProvider:
    def available(self) -> bool:
        return True

    def compose(self, references: list[Reference], *, timeout_s: float, max_tokens: int) -> dict:
        message = "Consulte os documentos indicados para confirmar a informação."
        return {"text": message, "chunk_ids": [ref.chunk_id for ref in references], "output_tokens": 13}


PROVIDERS: dict[str, GenerativeProvider] = {"simulated": SimulatedProvider()}
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="vetorml-generative")
_slots = BoundedSemaphore(2)


class ProviderUsage(BaseModel):
    provider: str
    status: str
    estimated_input_tokens: int
    output_tokens: int | None = None


def compose(name: str, refs: list[Reference], timeout: float, max_tokens: int) -> tuple[str | None, ProviderUsage]:
    usage = ProviderUsage(provider=name, status="unavailable",
                          estimated_input_tokens=sum((len(ref.model_dump_json()) + 3) // 4 for ref in refs))
    provider = PROVIDERS.get(name)
    if provider is None or not _slots.acquire(blocking=False):
        return None, usage
    try:
        future = _pool.submit(
            lambda: provider.compose(refs, timeout_s=timeout, max_tokens=max_tokens) if provider.available() else None
        )
    except RuntimeError:
        _slots.release()
        return None, usage
    future.add_done_callback(lambda _: _slots.release())
    try:
        raw = future.result(timeout=timeout)
        if raw is None:
            return None, usage
        result = Generated.model_validate(raw)
        usage.output_tokens = result.output_tokens
        if (result.output_tokens > max_tokens or len(result.text) > max_tokens * 4 or
                not set(result.chunk_ids) <= {ref.chunk_id for ref in refs}):
            usage.status = "invalid"
            return None, usage
    except TimeoutError:
        future.cancel()
        usage.status = "timeout"
        return None, usage
    except Exception:
        usage.status = "failure"
        return None, usage
    usage.status = "ok"
    return result.text, usage
