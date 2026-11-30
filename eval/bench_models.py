"""Compara os modelos candidatos de embedding no corpus fictício (só vetorial, sem banco).

Uso: python eval/bench_models.py <dir_modelos> <chave> <arquivo_onnx> [threads]
Cada execução roda em processo próprio para medir a memória residente (VmHWM) daquele modelo isolado.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from corpus import build  # noqa: E402

from vetorml.knowledge.chunking import chunk_segments, embedding_text  # noqa: E402
from vetorml.knowledge.embeddings import CANDIDATES, OnnxEmbeddingProvider  # noqa: E402
from vetorml.knowledge.extract import extract  # noqa: E402
from vetorml.knowledge.formats import DocFormat  # noqa: E402


def rss_mb(field: str = "VmHWM") -> float:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith(field):
            return int(line.split()[1]) / 1024
    return 0.0


def matches(expect: dict[str, object], chunk: dict[str, object]) -> bool:
    if chunk["doc"] != expect["doc"]:
        return False
    if "page" in expect:
        return chunk["page"] == expect["page"]
    return str(expect["section"]).lower() in (chunk["section"] or "").lower()


def main() -> None:
    model_dir, key, onnx_file = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
    threads = int(sys.argv[4]) if len(sys.argv) > 4 else 2
    spec = CANDIDATES[key]
    base_rss = rss_mb("VmRSS")

    chunks: list[dict[str, object]] = []
    for doc in build():
        ex = extract(DocFormat(doc.fmt), doc.data)
        for ch in chunk_segments(ex.segments):
            chunks.append({"doc": doc.key, "section": ch.section, "page": ch.page,
                           "text": embedding_text(ex.title, ch.section, ch.content)})

    t0 = time.perf_counter()
    provider = OnnxEmbeddingProvider(spec, model_dir / key, threads=threads, verify=False, onnx_file=onnx_file)
    load_s = time.perf_counter() - t0

    t0 = time.perf_counter()
    passages = provider.embed_passages([c["text"] for c in chunks])  # type: ignore[misc]
    index_s = time.perf_counter() - t0

    questions = json.loads((Path(__file__).parent / "questions.json").read_text())["questions"]
    latencies, hits1, hits3, rr, best_pos, best_neg = [], 0, 0, 0.0, [], []
    for item in questions:
        t0 = time.perf_counter()
        qv = provider.embed_query(item["q"])
        latencies.append((time.perf_counter() - t0) * 1000)
        sims = passages @ qv
        order = np.argsort(-sims)[:5]
        if item["expect"] is None:
            best_neg.append(float(sims[order[0]]))
            continue
        best_pos.append(float(sims[order[0]]))
        ranks = [i for i, idx in enumerate(order) if matches(item["expect"], chunks[idx])]
        if ranks:
            hits1 += ranks[0] == 0
            hits3 += ranks[0] < 3
            rr += 1 / (ranks[0] + 1)
    n = len(best_pos)
    # Limiar que melhor separa perguntas com e sem resposta (só diagnóstico; não é probabilidade).
    cands = sorted(set(best_pos + best_neg))
    best_thr, best_acc = 0.0, 0.0
    for thr in cands:
        acc = (sum(s >= thr for s in best_pos) + sum(s < thr for s in best_neg)) / (n + len(best_neg))
        if acc > best_acc:
            best_thr, best_acc = thr, acc
    print(json.dumps({
        "model": key, "onnx": onnx_file, "threads": threads, "chunks": len(chunks),
        "hit@1": round(hits1 / n, 3), "hit@3": round(hits3 / n, 3), "mrr@5": round(rr / n, 3),
        "pos_top_sim_min": round(min(best_pos), 3), "pos_top_sim_median": round(float(np.median(best_pos)), 3),
        "neg_top_sim_max": round(max(best_neg), 3), "neg_top_sim_median": round(float(np.median(best_neg)), 3),
        "sep_threshold": round(best_thr, 3), "sep_accuracy": round(best_acc, 3),
        "load_s": round(load_s, 2), "index_s": round(index_s, 2),
        "query_ms_p50": round(float(np.percentile(latencies, 50)), 1),
        "query_ms_p95": round(float(np.percentile(latencies, 95)), 1),
        "rss_base_mb": round(base_rss), "rss_peak_mb": round(rss_mb()),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
