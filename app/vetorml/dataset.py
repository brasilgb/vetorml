"""Dataset versionado para curadoria (VETORML-09.2). Exporta; não treina.

- Exemplos aprovados: feedback de classificação aprovado (ou incorporado) e verificado, com texto enviado por opt-in.
- Sinais implícitos: ações humanas na interface do consumidor ligadas à decisão da mensagem. Ficam em arquivo
  separado, sem texto, e nunca viram rótulo de treinamento sem curadoria.
- Escopo único (aplicação + tenant). Texto minimizado (URLs, e-mails, telefones e documentos removidos).
- Deduplicação pelo texto normalizado; rótulos conflitantes para o mesmo texto saem do dataset e são contados.
- Partição por grupo de conversa (hash estável com semente): mensagens da mesma conversa ficam na mesma partição.
- Reprodutível: mesma base, mesmo corte (as_of) e mesma semente geram arquivos byte a byte idênticos.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from vetorml.classification.text import normalize

FORMAT = "vetorml-dataset/1"
SPLITS = (("train", 80), ("validation", 90), ("test", 100))
MAX_CHARS = 500
_REDACTIONS = (
    (re.compile(r"https?://\S+|www\.\S+", re.I), "[url]"),
    (re.compile(r"[\w.+%-]+@[\w.-]+\.[a-z]{2,}", re.I), "[email]"),
    (re.compile(r"\d(?:[ .()/+\-]*\d){5,}"), "[numero]"),
)


def minimize(value: str) -> str:
    for pattern, replacement in _REDACTIONS:
        value = pattern.sub(replacement, value)
    return " ".join(value.split())[:MAX_CHARS]


def split_for(group: str, seed: str) -> str:
    bucket = int(hashlib.sha256(f"{seed}:{group}".encode()).hexdigest()[:8], 16) % 100
    return next(name for name, limit in SPLITS if bucket < limit)


@dataclass
class Dataset:
    application: str
    tenant: str
    as_of: datetime
    seed: str
    splits: dict[str, list[dict]] = field(default_factory=lambda: {name: [] for name, _ in SPLITS})
    signals: list[dict] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)

    def files(self) -> dict[str, bytes]:
        def jsonl(rows: list[dict]) -> bytes:
            return "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows).encode()

        out = {f"{name}.jsonl": jsonl(rows) for name, rows in self.splits.items()}
        out["implicit_signals.jsonl"] = jsonl(self.signals)
        return out

    def manifest(self, version: str | None = None) -> dict:
        files = self.files()
        digests = {name: hashlib.sha256(content).hexdigest() for name, content in sorted(files.items())}
        content_id = hashlib.sha256("".join(f"{n}:{d}\n" for n, d in digests.items()).encode()).hexdigest()
        return {
            "format": FORMAT,
            "version": version or content_id[:12],
            "content_sha256": content_id,
            "application": self.application,
            "tenant_id": self.tenant,
            "as_of": self.as_of.isoformat(),
            "split_seed": self.seed,
            "split_rule": "sha256(seed:grupo) % 100 → train < 80 ≤ validation < 90 ≤ test",
            "files": {name: {"sha256": digest, "rows": files[name].count(b"\n")} for name, digest in digests.items()},
            "stats": dict(sorted(self.stats.items())),
            "training": "não executado",
        }


def _label(row) -> str | None:  # noqa: ANN001
    if row.is_correct:
        return row.primary_intent
    return row.corrected_primary or (row.correct_intents[0] if row.correct_intents else None)


def build(session: Session, application: str, tenant: str, as_of: datetime, seed: str) -> Dataset:
    if as_of.tzinfo is None:
        raise ValueError("as_of exige fuso horário")
    scope = {"app": application, "tenant": tenant, "as_of": as_of}
    data = Dataset(application, tenant, as_of, seed)
    stats = {"approved_rows": 0, "empty_after_minimization": 0, "duplicates": 0, "label_conflicts": 0,
             "unlabeled": 0, "signals": 0, "signal_decisions": 0}

    rows = session.execute(text("""
        SELECT fb.id, fb.message_text, fb.is_correct, fb.corrected_primary, fb.correct_intents, fb.status,
               r.trace_id, r.channel, r.primary_intent, r.message_sha256, r.supervised_version, r.catalog_revision,
               cv.version AS classifier_version, d.trace_id AS decision_trace_id, d.engine_version, d.conversation_ref
        FROM vetorml.classification_feedback fb
        JOIN vetorml.classification_results r ON r.id = fb.result_id
            AND r.application_slug = fb.application_slug AND r.tenant_id = fb.tenant_id
        JOIN vetorml.classifier_versions cv ON cv.id = r.classifier_version_id
        LEFT JOIN vetorml.decisions d ON d.classification_trace_id = r.trace_id
            AND d.application_slug = fb.application_slug AND d.tenant_id = fb.tenant_id
        WHERE fb.application_slug = :app AND fb.tenant_id = :tenant
          AND fb.status IN ('approved', 'incorporated') AND fb.source_reliability = 'verified'
          AND fb.message_text IS NOT NULL AND fb.reviewed_at <= :as_of
        ORDER BY fb.id
    """), scope).all()

    by_text: dict[str, list[dict]] = {}
    for row in rows:
        stats["approved_rows"] += 1
        label = _label(row)
        content = minimize(row.message_text)
        if label is None:
            stats["unlabeled"] += 1
            continue
        if not normalize(content).strip():
            stats["empty_after_minimization"] += 1
            continue
        # Sem conversa conhecida, a própria mensagem é o grupo.
        group = row.conversation_ref or f"message:{row.message_sha256}"
        by_text.setdefault(hashlib.sha256(normalize(content).encode()).hexdigest(), []).append({
            "example_id": f"fb-{row.id}",
            "text": content,
            "label": label,
            "channel": row.channel,
            "group": hashlib.sha256(f"{seed}:{group}".encode()).hexdigest()[:16],
            "provenance": {
                "feedback_id": row.id, "feedback_status": row.status, "classification_trace_id": str(row.trace_id),
                "decision_trace_id": str(row.decision_trace_id) if row.decision_trace_id else None,
                "predicted_intent": row.primary_intent, "classifier_version": row.classifier_version,
                "supervised_version": row.supervised_version, "catalog_revision": row.catalog_revision,
                "engine_version": row.engine_version,
            },
            "_group": group,
        })

    for text_hash, examples in sorted(by_text.items()):
        if len({example["label"] for example in examples}) > 1:
            stats["label_conflicts"] += len(examples)
            continue
        stats["duplicates"] += len(examples) - 1
        kept = examples[0]  # menor id de feedback: determinístico
        kept["text_sha256"] = text_hash
        kept["split"] = split_for(kept.pop("_group"), seed)
        data.splits[kept["split"]].append(kept)
    for name in data.splits:
        data.splits[name].sort(key=lambda example: example["example_id"])

    signals = session.execute(text("""
        SELECT df.trace_id, df.signal, df.occurred_at, df.event_key, d.conversation_ref, d.engine_version,
               c.trace_id AS classification_trace_id, c.primary_intent, c.channel, c.score, c.message_sha256
        FROM vetorml.decision_feedback df
        JOIN vetorml.decisions d ON d.application_slug = df.application_slug AND d.tenant_id = df.tenant_id
            AND d.trace_id = df.trace_id
        JOIN vetorml.classification_results c ON c.trace_id = d.classification_trace_id
            AND c.application_slug = d.application_slug AND c.tenant_id = d.tenant_id
        WHERE df.application_slug = :app AND df.tenant_id = :tenant AND df.signal IS NOT NULL
          AND df.signal <> 'commercial_won' AND df.created_at <= :as_of
        ORDER BY df.trace_id, df.occurred_at, df.event_key
    """), scope).all()
    per_decision: dict[str, list] = {}
    for row in signals:
        stats["signals"] += 1
        per_decision.setdefault(str(row.trace_id), []).append(row)
    for trace, events in sorted(per_decision.items()):
        last = events[-1]  # ordem real do consumidor (occurred_at), não a de chegada
        group = last.conversation_ref or f"message:{last.message_sha256}"
        data.signals.append({
            "decision_trace_id": trace, "classification_trace_id": str(last.classification_trace_id),
            "predicted_intent": last.primary_intent, "confidence": round(float(last.score), 4),
            "channel": last.channel, "engine_version": last.engine_version,
            "final_signal": last.signal, "signal_sequence": [event.signal for event in events],
            "split": split_for(group, seed), "kind": "implicit",
        })
    stats["signal_decisions"] = len(data.signals)
    data.stats = stats
    return data


def write(data: Dataset, directory: Path, version: str | None = None) -> dict:
    """Grava em diretório novo (nunca sobrescreve), arquivos 0600 e manifesto com SHA-256 de cada arquivo."""
    manifest = data.manifest(version)
    target = directory / manifest["version"]
    target.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, content in {**data.files(), "manifest.json": json.dumps(
            manifest, ensure_ascii=False, indent=2, sort_keys=True).encode() + b"\n"}.items():
        fd = os.open(target / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
    return manifest
