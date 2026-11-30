"""Classificadores independentes. Cada um devolve um sinal por intenção em [0, 1]; nenhum decide nada sozinho.

- RegexClassifier / KeywordClassifier: determinísticos, sem modelo. Vários acertos se combinam por noisy-OR.
- EmbeddingClassifier: similaridade de cosseno com os exemplos da intenção (multilingual-e5-small já existente),
  convertida em sinal por uma rampa linear entre dois limiares. Similaridade NÃO é probabilidade.
- SupervisedClassifier: contrato para modelos treinados no futuro (nenhuma implementação nesta etapa).
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Protocol

import numpy as np

from vetorml.classification.catalog import Catalog, Rule
from vetorml.classification.text import is_negated, normalize, normalize_raw


@dataclass(frozen=True, slots=True)
class Message:
    raw: str
    channel: str
    normalized: str = ""
    raw_normalized: str = ""

    @classmethod
    def build(cls, raw: str, channel: str) -> Message:
        return cls(raw=raw, channel=channel, normalized=normalize(raw), raw_normalized=normalize_raw(raw))


@dataclass(slots=True)
class Signals:
    """Sinal por intenção e os termos que o produziram (para rastreabilidade, sem o texto da mensagem)."""

    scores: dict[str, float] = field(default_factory=dict)
    matches: dict[str, list[str]] = field(default_factory=dict)
    negated: dict[str, list[str]] = field(default_factory=dict)


class IntentClassifier(Protocol):
    method: str

    def score(self, message: Message, catalog: Catalog) -> Signals: ...


class SupervisedClassifier(Protocol):
    """Contrato para classificadores treinados (VETORML futuro). `version` vai para o resultado."""

    method: str
    version: str

    def score(self, message: Message, catalog: Catalog) -> Signals: ...


def noisy_or(values: list[float]) -> float:
    acc = 1.0
    for v in values:
        acc *= 1.0 - min(max(v, 0.0), 1.0)
    return 1.0 - acc


@lru_cache(maxsize=2048)
def keyword_regex(pattern: str) -> re.Pattern[str]:
    """Palavra-chave/frase normalizada; '*' no fim casa o radical. Sempre em limite de palavra."""
    stem = pattern.endswith("*")
    body = re.escape(normalize(pattern.rstrip("*")))
    return re.compile(rf"(?<!\w){body}{r'\w*' if stem else ''}(?!\w)")


@lru_cache(maxsize=1024)
def compiled_regex(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)


def _rule_allows(rule: Rule, channel: str) -> bool:
    return rule.channels is None or channel in rule.channels


class _RuleClassifier:
    kind = ""
    method = ""

    def _search(self, rule: Rule, message: Message) -> re.Match[str] | None:
        raise NotImplementedError

    def _text(self, message: Message) -> str:
        raise NotImplementedError

    def score(self, message: Message, catalog: Catalog) -> Signals:
        out = Signals()
        for slug, intent in catalog.intents.items():
            hits: list[float] = []
            for rule in intent.rules:
                if rule.kind != self.kind or not _rule_allows(rule, message.channel):
                    continue
                m = self._search(rule, message)
                if m is None:
                    continue
                if rule.negatable and is_negated(self._text(message), m.start()):
                    out.negated.setdefault(slug, []).append(rule.pattern)
                    continue
                hits.append(rule.weight)
                out.matches.setdefault(slug, []).append(rule.pattern)
            if hits:
                out.scores[slug] = noisy_or(hits)
        return out


class KeywordClassifier(_RuleClassifier):
    kind = "keyword"
    method = "keywords"

    def _text(self, message: Message) -> str:
        return message.normalized

    def _search(self, rule: Rule, message: Message) -> re.Match[str] | None:
        return keyword_regex(rule.pattern).search(message.normalized)


class RegexClassifier(_RuleClassifier):
    kind = "regex"
    method = "rules"

    def _text(self, message: Message) -> str:
        return message.raw_normalized

    def _search(self, rule: Rule, message: Message) -> re.Match[str] | None:
        # Padrões vêm só da migração/CLI (validados); aplicados também ao texto normalizado sem pontuação.
        rx = compiled_regex(rule.pattern)
        return rx.search(message.raw_normalized) or rx.search(message.normalized)


class TextEmbedder(Protocol):
    def embed_queries(self, texts: list[str]) -> np.ndarray: ...


class _VectorCache:
    """LRU de vetores dos exemplos por texto: o catálogo é pequeno e muda pouco; evita recalcular a cada chamada."""

    def __init__(self, maxsize: int = 4096) -> None:
        self._data: OrderedDict[str, np.ndarray] = OrderedDict()
        self._lock = threading.Lock()
        self.maxsize = maxsize

    def get_many(self, embedder: TextEmbedder, texts: list[str]) -> np.ndarray:
        with self._lock:
            missing = [t for t in dict.fromkeys(texts) if t not in self._data]
        if missing:
            vectors = embedder.embed_queries(missing)
            with self._lock:
                for t, v in zip(missing, vectors, strict=True):
                    self._data[t] = v
                    self._data.move_to_end(t)
                while len(self._data) > self.maxsize:
                    self._data.popitem(last=False)
        with self._lock:
            return np.vstack([self._data[t] for t in texts])

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


EXAMPLE_VECTORS = _VectorCache()


class EmbeddingClassifier:
    method = "embeddings"

    def __init__(self, embedder: TextEmbedder, low: float, high: float, top_n: int = 2,
                 cache: _VectorCache = EXAMPLE_VECTORS) -> None:
        if not 0 <= low < high <= 1:
            raise ValueError("limiares de similaridade inválidos")
        self.embedder, self.low, self.high, self.top_n, self.cache = embedder, low, high, top_n, cache
        self.similarities: dict[str, float] = {}

    def ramp(self, similarity: float) -> float:
        return min(max((similarity - self.low) / (self.high - self.low), 0.0), 1.0)

    def score(self, message: Message, catalog: Catalog) -> Signals:
        out = Signals()
        owners: list[str] = []
        texts: list[str] = []
        for slug, intent in catalog.intents.items():
            for ex in intent.examples:
                owners.append(slug)
                texts.append(ex.text)
        if not texts:
            return out
        query = self.embedder.embed_queries([message.raw])[0]
        sims = self.cache.get_many(self.embedder, texts) @ query
        per_intent: dict[str, list[float]] = {}
        for slug, sim in zip(owners, sims.tolist(), strict=True):
            per_intent.setdefault(slug, []).append(float(sim))
        for slug, values in per_intent.items():
            top = sorted(values, reverse=True)[: self.top_n]
            similarity = sum(top) / len(top)
            self.similarities[slug] = round(similarity, 4)
            signal = self.ramp(similarity)
            if signal > 0:
                out.scores[slug] = signal
        return out
