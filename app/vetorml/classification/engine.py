"""Motor de classificação: orquestra classificadores → combinação → decisão. Puro (sem banco), testável isoladamente.

Camadas separadas:
1. Classificação (classifiers.py): sinais por intenção.
2. Decisão (decision.py): intenção principal, secundárias, desconhecida e necessidade de revisão humana.
3. Execução de ações: fora do VetorML nesta etapa (ver actions.py). O motor nunca exclui mensagens, responde ou
   dispara ações; o consumidor decide o que fazer com o resultado.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from vetorml.classification.catalog import Catalog
from vetorml.classification.classifiers import (
    EmbeddingClassifier,
    IntentClassifier,
    KeywordClassifier,
    Message,
    RegexClassifier,
    Signals,
    SupervisedClassifier,
    TextEmbedder,
)
from vetorml.classification.decision import METHOD_WEIGHTS, Decision, Thresholds, combine, decide, decide_supervised

ENGINE_NAME = "vetorml-intent"
ENGINE_VERSION = "1.0.0"
CONTEXT_MESSAGES_USED = 3

logger = logging.getLogger("vetorml.classification")


@dataclass(slots=True)
class Outcome:
    decision: Decision
    catalog: Catalog
    degraded: bool
    timings_ms: dict[str, float] = field(default_factory=dict)
    similarities: dict[str, float] = field(default_factory=dict)
    supervised_version: str | None = None


def _context_signals(texts: list[str], channel: str, catalog: Catalog) -> Signals | None:
    """Só regras determinísticas no contexto (barato). Por intenção, o maior sinal entre as últimas mensagens."""
    recent = [t for t in texts if t.strip()][-CONTEXT_MESSAGES_USED:]
    if not recent:
        return None
    out = Signals()
    for text in recent:
        msg = Message.build(text, channel)
        for clf in (RegexClassifier(), KeywordClassifier()):
            for slug, value in clf.score(msg, catalog).scores.items():
                weighted = value * METHOD_WEIGHTS[clf.method]
                out.scores[slug] = max(out.scores.get(slug, 0.0), weighted)
    return out


def classify(catalog: Catalog, text: str, channel: str, context: list[str] | None = None,
             embedder: TextEmbedder | None = None, thresholds: Thresholds | None = None,
             embedding_low: float = 0.82, embedding_high: float = 0.92, embeddings_expected: bool = True,
             supervised: SupervisedClassifier | None = None, supervised_unavailable: bool = False) -> Outcome:
    t = thresholds or Thresholds()
    timings: dict[str, float] = {}
    message = Message.build(text, channel)

    started = time.perf_counter()
    classifiers: list[IntentClassifier] = [RegexClassifier(), KeywordClassifier()]
    signals: dict[str, Signals] = {c.method: c.score(message, catalog) for c in classifiers}
    timings["rules"] = round((time.perf_counter() - started) * 1000, 2)

    degraded = supervised_unavailable
    similarities: dict[str, float] = {}
    if embedder is not None:
        started = time.perf_counter()
        emb = EmbeddingClassifier(embedder, embedding_low, embedding_high)
        try:
            signals[emb.method] = emb.score(message, catalog)
            similarities = emb.similarities
        except Exception as exc:  # noqa: BLE001 - modelo indisponível não derruba a classificação por regras
            degraded = True
            logger.error("embeddings indisponíveis na classificação", extra={"fields": {"error_type": type(exc).__name__}})
        timings["embeddings"] = round((time.perf_counter() - started) * 1000, 2)
    elif embeddings_expected:
        degraded = True

    ctx = _context_signals(context or [], channel, catalog)
    candidates = combine(signals, ctx, catalog, len(message.normalized.split()))
    supervised_version = None
    decision = None
    if supervised is not None:
        started = time.perf_counter()
        try:
            decision = decide_supervised(supervised.score(message, catalog), catalog,
                                         supervised.policy, candidates, degraded)
            supervised_version = supervised.version
        except Exception as exc:  # noqa: BLE001 - mantém o fallback em falhas do provedor
            degraded = True
            logger.error("supervisão indisponível", extra={"fields": {"error_type": type(exc).__name__}})
        timings["supervised"] = round((time.perf_counter() - started) * 1000, 2)
    if decision is None:
        decision = decide(candidates, catalog, t, degraded=degraded)
    return Outcome(decision, catalog, degraded, timings, similarities, supervised_version)
