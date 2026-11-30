"""Motor de embeddings desacoplado (interface EmbeddingProvider) com implementação ONNX Runtime em CPU.

- Sem GPU, sem API externa, sem PyTorch: só onnxruntime + tokenizers + numpy.
- Modelo fixado por repositório, revisão (commit) e SHA-256 do arquivo; baixado no build da imagem.
- Um único carregamento por processo (lazy) e execução serializada por lock: limita CPU e memória.
"""

from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Protocol

import numpy as np


@dataclass(frozen=True, slots=True)
class ModelSpec:
    key: str  # identificador estável gravado em embedding_models.name
    hf_repo: str
    revision: str
    onnx_file: str
    onnx_sha256: str
    tokenizer_file: str
    tokenizer_sha256: str
    dimension: int
    max_tokens: int
    query_prefix: str
    passage_prefix: str
    license: str

    @property
    def version(self) -> str:
        return f"{self.revision[:12]}:{Path(self.onnx_file).stem}"


# Candidatos avaliados na VETORML-02 (ver docs/VETORML-02.md). Ambos com licença comercial permissiva.
CANDIDATES: dict[str, ModelSpec] = {
    "multilingual-e5-small": ModelSpec(
        key="multilingual-e5-small",
        hf_repo="intfloat/multilingual-e5-small",
        revision="614241f622f53c4eeff9890bdc4f31cfecc418b3",
        onnx_file="onnx/model_qint8_avx512_vnni.onnx",
        onnx_sha256="dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88",
        tokenizer_file="onnx/tokenizer.json",
        tokenizer_sha256="0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
        dimension=384,
        max_tokens=512,
        query_prefix="query: ",
        passage_prefix="passage: ",
        license="MIT",
    ),
    "paraphrase-multilingual-MiniLM-L12-v2": ModelSpec(
        key="paraphrase-multilingual-MiniLM-L12-v2",
        hf_repo="sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
        revision="e8f8c211226b894fcb81acc59f3b34ba3efd5f42",
        onnx_file="onnx/model_qint8_avx512_vnni.onnx",
        onnx_sha256="783fea82d71a58179b830a4dbd2d58447e640609e98eedf9ffa12622d375a672",
        tokenizer_file="tokenizer.json",
        tokenizer_sha256="2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8",
        dimension=384,
        max_tokens=128,
        query_prefix="",
        passage_prefix="",
        license="Apache-2.0",
    ),
}


class EmbeddingProvider(Protocol):
    spec: ModelSpec

    def embed_passages(self, texts: list[str]) -> np.ndarray: ...

    def embed_query(self, text: str) -> np.ndarray: ...


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


class OnnxEmbeddingProvider:
    """Mean pooling + normalização L2 (similaridade de cosseno = produto interno)."""

    def __init__(self, spec: ModelSpec, model_dir: Path, threads: int = 1, batch_size: int = 16,
                 verify: bool = True, onnx_file: str | None = None) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        if hasattr(ort, "disable_telemetry_events"):
            ort.disable_telemetry_events()  # sem telemetria; o serviço não tem saída para a internet

        self.spec = spec
        onnx_path = model_dir / (onnx_file or spec.onnx_file)
        tok_path = model_dir / spec.tokenizer_file
        if verify:
            for path, expected in ((onnx_path, spec.onnx_sha256), (tok_path, spec.tokenizer_sha256)):
                if sha256_file(path) != expected:
                    raise RuntimeError(f"checksum divergente em {path.name}")
        self.tokenizer = Tokenizer.from_file(str(tok_path))
        self.tokenizer.enable_truncation(max_length=spec.max_tokens)
        self.tokenizer.enable_padding(pad_id=self.tokenizer.token_to_id("<pad>") or 0, pad_token="<pad>")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = 1
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        opts.enable_cpu_mem_arena = False  # devolve memória entre lotes de tamanhos diferentes
        self.session = ort.InferenceSession(str(onnx_path), sess_options=opts, providers=["CPUExecutionProvider"])
        self._inputs = {i.name for i in self.session.get_inputs()}
        self.batch_size = batch_size
        self._lock = threading.Lock()

    def _encode(self, texts: list[str]) -> np.ndarray:
        out: list[np.ndarray] = []
        for start in range(0, len(texts), self.batch_size):
            batch = self.tokenizer.encode_batch(texts[start:start + self.batch_size])
            ids = np.asarray([e.ids for e in batch], dtype=np.int64)
            mask = np.asarray([e.attention_mask for e in batch], dtype=np.int64)
            feed = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in self._inputs:
                feed["token_type_ids"] = np.zeros_like(ids)
            with self._lock:
                hidden = self.session.run(None, feed)[0]
            m = mask[..., None].astype(np.float32)
            pooled = (hidden * m).sum(axis=1) / np.clip(m.sum(axis=1), 1e-9, None)
            pooled /= np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12, None)
            out.append(pooled.astype(np.float32))
        return np.vstack(out) if out else np.zeros((0, self.spec.dimension), dtype=np.float32)

    def embed_passages(self, texts: list[str]) -> np.ndarray:
        return self._encode([self.spec.passage_prefix + t for t in texts])

    def embed_query(self, text: str) -> np.ndarray:
        return self._encode([self.spec.query_prefix + text])[0]

    def embed_queries(self, texts: list[str]) -> np.ndarray:
        """Comparação simétrica (mensagem x exemplos, VETORML-03): o E5 recomenda o prefixo de consulta nos dois lados."""
        return self._encode([self.spec.query_prefix + t for t in texts])

    def token_count(self, text: str) -> int:
        return len(self.tokenizer.encode(text).ids)


@lru_cache(maxsize=1)
def get_provider(key: str, model_dir: str, threads: int) -> OnnxEmbeddingProvider:
    started = time.perf_counter()
    provider = OnnxEmbeddingProvider(CANDIDATES[key], Path(model_dir) / key, threads=threads)
    provider.load_seconds = round(time.perf_counter() - started, 2)  # type: ignore[attr-defined]
    return provider
