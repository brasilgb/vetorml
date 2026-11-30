"""Inferência linear com artefatos JSON verificados e sem desserialização executável."""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path

import numpy as np

from vetorml.classification.catalog import UNKNOWN_SLUG, Catalog
from vetorml.classification.classifiers import Message, Signals, TextEmbedder
from vetorml.classification.text import normalize

ALGORITHMS = {"embedding-ridge", "embedding-logistic", "lexical-ridge", "hybrid"}
EMBEDDING_DIMENSION = 384
EMBEDDING_REVISION = "multilingual-e5-small@614241f622f53c4eeff9890bdc4f31cfecc418b3"
MAX_ARTIFACT_BYTES = 8 * 1024 * 1024


def terms(text: str) -> Counter[str]:
    words = normalize(text).split()
    counts = Counter(f"w:{word}" for word in words)
    for word in words:
        padded = f"^{word}$"
        counts.update(f"c:{padded[i:i + n]}" for n in (3, 4) for i in range(len(padded) - n + 1))
    return counts


def lexical_vector(counts: Counter[str], vocabulary: dict[str, int], idf: np.ndarray) -> np.ndarray:
    vector = np.zeros(len(vocabulary), dtype=np.float32)
    for term, count in counts.items():
        index = vocabulary.get(term)
        if index is not None:
            vector[index] = 1 + math.log(count)
    vector *= idf
    return vector / max(float(np.linalg.norm(vector)), 1e-9)


def sigmoid(values: np.ndarray) -> np.ndarray:
    return 1 / (1 + np.exp(-np.clip(values, -40, 40)))


class LinearClassifier:
    method = "supervised"

    def __init__(self, data: dict, embedder: TextEmbedder | None = None):
        if data["schema"] != 1 or data["algorithm"] not in ALGORITHMS:
            raise ValueError("formato ou algoritmo incompatível")
        self.version = data["version"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,63}", self.version):
            raise ValueError("versão inválida")
        self.labels = data["labels"]
        if (not 2 <= len(self.labels) <= 64 or len(set(self.labels)) != len(self.labels)
                or UNKNOWN_SLUG not in self.labels):
            raise ValueError("rótulos inválidos")
        self.algorithm = data["algorithm"]
        self.embedder = embedder
        self.blocks = {}
        for name, block in data["blocks"].items():
            columns = EMBEDDING_DIMENSION if name == "embedding" else len(block["vocabulary"])
            weights = np.asarray(block["weights"], dtype=np.float32)
            bias = np.asarray(block["bias"], dtype=np.float32)
            if weights.shape != (columns, len(self.labels)) or bias.shape != (len(self.labels),):
                raise ValueError("dimensões inválidas")
            if not np.isfinite(weights).all() or not np.isfinite(bias).all():
                raise ValueError("coeficientes inválidos")
            self.blocks[name] = (weights, bias)
        expected = {"embedding", "lexical"} if self.algorithm == "hybrid" else {self.algorithm.split("-")[0]}
        if set(self.blocks) != expected:
            raise ValueError("blocos incompatíveis")
        self.center = np.asarray(data["blocks"].get("embedding", {}).get("center", []), dtype=np.float32)
        if "embedding" in expected and (data["embeddings"] != EMBEDDING_REVISION
                                        or self.center.shape != (EMBEDDING_DIMENSION,)
                                        or not np.isfinite(self.center).all()):
            raise ValueError("embeddings incompatíveis")
        lexical = data["blocks"].get("lexical", {})
        self.vocabulary = {term: i for i, term in enumerate(lexical.get("vocabulary", []))}
        self.idf = np.asarray(lexical.get("idf", []), dtype=np.float32)
        if "lexical" in expected and (len(self.vocabulary) != self.blocks["lexical"][0].shape[0]
                                     or self.idf.shape != (len(self.vocabulary),)
                                     or not np.isfinite(self.idf).all() or (self.idf <= 0).any()):
            raise ValueError("vocabulário inválido")
        self.policy = data["policy"]
        for key in ("primary", "secondary", "review", "margin"):
            if not 0 <= self.policy[key] <= 1:
                raise ValueError("limiar inválido")
        if self.policy["review"] < self.policy["primary"]:
            raise ValueError("limiar de revisão insuficiente")

    def score(self, message: Message, catalog: Catalog) -> Signals:
        vectors = {}
        if "embedding" in self.blocks:
            if self.embedder is None:
                raise RuntimeError("embeddings indisponíveis")
            vectors["embedding"] = (self.embedder.embed_queries([message.raw])[0] - self.center) * 8
        if "lexical" in self.blocks:
            vectors["lexical"] = lexical_vector(terms(message.raw), self.vocabulary, self.idf)
        scores = []
        for name, vector in vectors.items():
            weights, bias = self.blocks[name]
            raw = vector @ weights + bias
            if not np.isfinite(raw).all():
                raise ValueError("inferência inválida")
            scores.append(sigmoid(raw) if self.algorithm == "embedding-logistic" else np.clip(raw, 0, 1))
        values = np.mean(scores, axis=0)
        return Signals(scores={label: float(value) for label, value in zip(self.labels, values, strict=True)
                               if label in catalog.intents and value > 0})


@lru_cache(maxsize=4)
def load_verified(path: Path, sha256: str, embedder: TextEmbedder | None) -> LinearClassifier:
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError("hash ausente ou inválido")
    with path.open("rb") as source:
        raw = source.read(MAX_ARTIFACT_BYTES + 1)
    if len(raw) > MAX_ARTIFACT_BYTES or hashlib.sha256(raw).hexdigest() != sha256:
        raise ValueError("artefato excede limite ou hash diverge")
    data = json.loads(raw)
    if not re.fullmatch(r"[0-9a-f]{64}", data["dataset_sha256"]):
        raise ValueError("artefato sem identificação do dataset")
    return LinearClassifier(data, embedder)
