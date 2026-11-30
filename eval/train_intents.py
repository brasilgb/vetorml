"""Treino offline. A seleção de algoritmo e limiares termina antes de medir o teste."""
import argparse
import hashlib
import json
import resource
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from itertools import product
from pathlib import Path

import numpy as np

from vetorml.classification.catalog import UNKNOWN_SLUG, Catalog, Example, Intent, Rule
from vetorml.classification.classifiers import Message
from vetorml.classification.decision import Candidate, decide_supervised
from vetorml.classification.engine import classify
from vetorml.classification.supervised import (
    EMBEDDING_REVISION,
    LinearClassifier,
    lexical_vector,
    sigmoid,
    terms,
)
from vetorml.config import get_settings
from vetorml.knowledge.search import load_provider

ROOT = Path(__file__).resolve().parent.parent
DRAFT_POLICY = {"primary": 0.45, "secondary": 0.40, "review": 0.60, "margin": 0.10}


def load_corpus(path, frozen, labels):
    raw = path.read_bytes()
    rows = defaultdict(list)
    groups, texts, ids = {}, set(), set()
    frozen_bytes = bytearray()
    for line in raw.splitlines(keepends=True):
        row = json.loads(line)
        key = row["split"]
        if key not in {"train", "validation", "test"} or groups.setdefault(row["group"], key) != key:
            raise ValueError("partições ou grupos inválidos")
        text = row["text"].strip().casefold()
        if not text or text in texts or row["id"] in ids:
            raise ValueError("registro vazio ou duplicado")
        if row["source"] != "synthetic" or row["language"] != "pt-BR":
            raise ValueError("somente dados sintéticos pt-BR são admitidos")
        if not {row["primary"], *row["secondary"]} <= set(labels) or row["primary"] in row["secondary"]:
            raise ValueError("rótulos inválidos")
        texts.add(text)
        ids.add(row["id"])
        rows[key].append(row)
        if key == "test":
            frozen_bytes.extend(line)
    if hashlib.sha256(frozen_bytes).hexdigest() != frozen.read_text().strip():
        raise ValueError("hash do teste congelado divergente")
    if len(ids) < 1600 or len({row["dataset_version"] for part in rows.values() for row in part}) != 1:
        raise ValueError("corpus insuficiente ou com versões misturadas")
    if any({row["primary"] for row in rows[key]} != set(labels) for key in ("train", "validation", "test")):
        raise ValueError("partição sem cobertura do catálogo")
    return rows, hashlib.sha256(raw).hexdigest()


def ridge(features, targets, penalty):
    bias = targets.mean(axis=0)
    residual = targets - bias
    samples, columns = features.shape
    if columns > samples:
        gram = features @ features.T + penalty * np.eye(samples)
        weights = features.T @ np.linalg.solve(gram, residual)
    else:
        gram = features.T @ features + penalty * np.eye(columns)
        weights = np.linalg.solve(gram, features.T @ residual)
    return weights, bias


def logistic(features, targets):
    weights = np.zeros((features.shape[1], targets.shape[1]), dtype=np.float32)
    bias = np.full(targets.shape[1], -2.3, dtype=np.float32)
    for _ in range(360):
        errors = (sigmoid(features @ weights + bias) - targets) / len(features)
        weights -= 0.8 * (features.T @ errors + 0.0006 * weights)
        bias -= 0.8 * errors.sum(axis=0)
    return weights, bias


def block(weights, bias, **metadata):
    return {"weights": weights.round(8).tolist(), "bias": bias.round(8).tolist(), **metadata}


def summarize(rows, decisions, labels):
    matrix = Counter((row["primary"], decision.primary) for row, decision in zip(rows, decisions, strict=True))
    per_intent = {}
    for label in labels:
        tp = matrix[label, label]
        actual = sum(matrix[label, other] for other in labels)
        predicted = sum(matrix[other, label] for other in labels)
        per_intent[label] = {"support": actual, "precision": tp / predicted if predicted else 0,
                             "recall": tp / actual if actual else 0,
                             "f1": 2 * tp / (actual + predicted) if actual + predicted else 0}
    in_domain = [(row, d) for row, d in zip(rows, decisions, strict=True)
                 if not row["ambiguous"] and not row["out_of_domain"]]
    accepted = [(row, d) for row, d in zip(rows, decisions, strict=True) if not d.needs_review]
    secondary = [(set(row["secondary"]), {item.slug for item in d.secondary})
                 for row, d in zip(rows, decisions, strict=True)]
    hits = sum(len(expected & predicted) for expected, predicted in secondary)
    total_secondary = sum(len(expected) + len(predicted) for expected, predicted in secondary)
    correct = sum(matrix[label, label] for label in labels)
    return {
        "n": len(rows), "correct": correct, "accuracy": correct / len(rows),
        "macro_f1": sum(item["f1"] for item in per_intent.values()) / len(labels),
        "in_domain_accuracy": sum(row["primary"] == d.primary for row, d in in_domain) / len(in_domain),
        "in_domain_automatic_coverage": sum(not d.needs_review for _, d in in_domain) / len(in_domain),
        "automatic_count": len(accepted),
        "automatic_precision": sum(row["primary"] == d.primary for row, d in accepted) / len(accepted) if accepted else None,
        "unknown": sum(d.unknown for d in decisions),
        "secondary_support": sum(len(expected) for expected, _ in secondary),
        "secondary_micro_f1": 2 * hits / total_secondary if total_secondary else 0,
        "classification_top3": sum(row["primary"] in {item.slug for item in d.candidates[:3]}
                                   for row, d in in_domain) / len(in_domain),
        "special_cases": {
            flag: {"count": sum(row[flag] for row in rows),
                   "abstentions": sum(row[flag] and d.unknown for row, d in zip(rows, decisions, strict=True))}
            for flag in ("ambiguous", "out_of_domain")
        },
        "per_intent": per_intent,
        "confusion": {a: {b: matrix[a, b] for b in labels if matrix[a, b]} for a in labels},
    }


def choose_policy(rows, scores, baselines, catalog, labels):
    best = None
    for primary, secondary, review, margin in product(
            (0.25, 0.35, 0.45, 0.55), (0.24, 0.34, 0.44), (0.60, 0.70, 0.80), (0.10, 0.15, 0.20)):
        policy = dict(primary=primary, secondary=secondary, review=review, margin=margin)
        decisions = [decide_supervised(score, catalog, policy, baseline, False)
                     for score, baseline in zip(scores, baselines, strict=True)]
        metrics = summarize(rows, decisions, labels)
        precision = metrics["automatic_precision"] or 0
        quality = (metrics["macro_f1"] + 0.20 * metrics["secondary_micro_f1"]
                   + 0.20 * metrics["in_domain_automatic_coverage"] - 0.75 * max(0.95 - precision, 0))
        if best is None or quality > best[0]:
            best = quality, policy, metrics
    return best


def make_catalog():
    data = json.loads((ROOT / "migrations/data/0003_intent_catalog.json").read_text())["intents"]
    intents = {}
    for i, item in enumerate(data, 1):
        intent = Intent(i, item["slug"], item["name"], item["category"], "global", item.get("priority", 1),
                        item.get("review_always", False))
        intent.rules = [Rule(j, kind, rule["pattern"], rule["weight"], rule.get("negatable", False))
                        for kind, key in (("keyword", "keywords"), ("regex", "patterns"))
                        for j, rule in enumerate(item.get(key, []), 1)]
        intent.examples = [Example(j, example if isinstance(example, str) else example["text"])
                           for j, example in enumerate(item.get("examples", []), 1)]
        intents[intent.slug] = intent
    return Catalog(intents, "seed-0003")


def measure(rows, catalog, provider, model, labels):
    cpu, started = time.process_time(), time.perf_counter()
    decisions, latencies = [], []
    for row in rows:
        tick = time.perf_counter()
        decisions.append(classify(catalog, row["text"], "whatsapp", embedder=provider, supervised=model).decision)
        latencies.append(1000 * (time.perf_counter() - tick))
    return summarize(rows, decisions, labels) | {
        "engine_latency_ms": {f"p{p}": float(np.percentile(latencies, p)) for p in (50, 95, 99)},
        "engine_cpu_s": time.process_time() - cpu,
        "engine_rps": len(rows) / (time.perf_counter() - started),
    }


def train(args):
    started, cpu = time.perf_counter(), time.process_time()
    catalog = make_catalog()
    labels = sorted(catalog.intents)
    rows, dataset_hash = load_corpus(args.dataset, args.frozen, labels)
    training = rows["train"]
    provider = load_provider(get_settings())
    embeddings = provider.embed_queries([r["text"] for r in training])
    center = embeddings.mean(axis=0)
    features = (embeddings - center) * 8
    targets = np.zeros((len(training), len(labels)), dtype=np.float32)
    for i, row in enumerate(training):
        targets[i, labels.index(row["primary"])] = 1
        for label in row["secondary"]:
            targets[i, labels.index(label)] = 0.65
    counts = [terms(row["text"]) for row in training]
    df = Counter(term for counts_by_doc in counts for term in counts_by_doc)
    vocabulary = sorted(term for term, count in df.items() if count >= 3)
    idf = np.asarray([np.log((len(training) + 1) / (df[term] + 1)) + 1 for term in vocabulary], np.float32)
    indices = {term: i for i, term in enumerate(vocabulary)}
    lexical_features = np.stack([lexical_vector(count, indices, idf) for count in counts])
    dense = block(*ridge(features, targets, 0.65), center=center.tolist())
    log = block(*logistic(features, targets), center=center.tolist())
    lexical = block(*ridge(lexical_features, targets, 0.3), vocabulary=vocabulary, idf=idf.tolist())
    candidates = {"embedding-ridge": {"embedding": dense}, "embedding-logistic": {"embedding": log},
                  "lexical-ridge": {"lexical": lexical}, "hybrid": {"embedding": dense, "lexical": lexical}}
    validation = rows["validation"]
    baseline = [classify(catalog, row["text"], "whatsapp", embedder=provider).decision.candidates
                for row in validation]
    validation_reports = {}
    models = {}
    selection = {}
    for algorithm, blocks in candidates.items():
        payload = {"schema": 1, "version": args.version, "labels": labels, "algorithm": algorithm,
                   "blocks": blocks, "policy": DRAFT_POLICY, "embeddings": EMBEDDING_REVISION,
                   "dataset_sha256": dataset_hash}
        model = LinearClassifier(payload, provider)
        scores = [model.score(Message.build(row["text"], "whatsapp"), catalog) for row in validation]
        objective, policy, metrics = choose_policy(validation, scores, baseline, catalog, labels)
        payload["policy"] = policy
        models[algorithm] = payload
        selection[algorithm] = objective
        validation_reports[algorithm] = {"objective": objective, "policy": policy, "metrics": metrics}
    selected = max(selection, key=selection.get)
    payload = models[selected]
    artifact = json.dumps(payload, separators=(",", ":"), sort_keys=True, allow_nan=False).encode()
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "model.json").write_bytes(artifact)
    train_resources = {"wall_s": time.perf_counter() - started, "cpu_s": time.process_time() - cpu,
                       "peak_rss_mib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024}
    model = LinearClassifier(payload, provider)
    test = rows["test"]
    baseline_test = measure(test, catalog, provider, None, labels)
    selected_test = measure(test, catalog, provider, model, labels)
    historical = [{"text": row["message"], "primary": row["primary"],
                   "ambiguous": row["primary"] == UNKNOWN_SLUG, "out_of_domain": False,
                   "secondary": [row["secondary"]] if "secondary" in row else []}
                  for row in json.loads((ROOT / "eval/intent-holdout.json").read_text())]
    report = {"version": args.version, "trained_at": datetime.now(timezone.utc).isoformat(),
              "status": "candidate", "algorithm": selected, "dataset_sha256": dataset_hash,
              "test_sha256": args.frozen.read_text().strip(), "artifact_sha256": hashlib.sha256(artifact).hexdigest(),
              "embeddings": EMBEDDING_REVISION, "configuration": payload["policy"], "artifact_bytes": len(artifact),
              "distribution": {part: dict(Counter(r["primary"] for r in data)) for part, data in rows.items()},
              "group_counts": {part: len({r["group"] for r in data}) for part, data in rows.items()},
              "training_resources": train_resources, "validation": validation_reports, "baseline_test": baseline_test,
              "selected_test": selected_test, "historical_selected": measure(historical, catalog, provider, model, labels)}
    (args.output / "manifest.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--dataset", type=Path, default=ROOT / "eval/ptbr-intents-1.jsonl")
    parser.add_argument("--frozen", type=Path, default=ROOT / "eval/ptbr-intents-1.test.sha256")
    parser.add_argument("--output", type=Path, required=True)
    train(parser.parse_args())
