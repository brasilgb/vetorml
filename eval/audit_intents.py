"""Explica o resultado histórico com as contribuições observadas pelo motor em cada caso."""
import json

from train_intents import ROOT, make_catalog
from vetorml.classification.decision import Thresholds
from vetorml.classification.engine import classify
from vetorml.config import get_settings
from vetorml.knowledge.search import load_provider


if __name__ == "__main__":
    catalog = make_catalog()
    provider = load_provider(get_settings())
    thresholds = Thresholds()
    audited = []
    for index, row in enumerate(json.loads((ROOT / "eval/intent-holdout.json").read_text()), 1):
        decision = classify(catalog, row["message"], "whatsapp", embedder=provider).decision
        missing = set([row["secondary"]] if row.get("secondary") else []) - {c.slug for c in decision.secondary}
        if decision.primary == row["primary"] and not decision.unknown and not missing:
            continue
        candidates = {c.slug: c for c in decision.candidates}
        expected = candidates.get(row["primary"])
        diagnosis = []
        if decision.unknown:
            diagnosis.append("abstenção do motor")
        if expected is None:
            diagnosis.append("rótulo esperado abaixo dos cinco candidatos registrados ou sem sinal")
        elif expected.score < thresholds.primary:
            diagnosis.append("sinais do esperado abaixo do limiar primário")
        elif decision.primary != row["primary"]:
            diagnosis.append("o esperado atingiu o limiar, mas perdeu na priorização ou pontuação")
        if missing:
            diagnosis.append("intenção secundária ausente no resultado")
        audited.append({
            "case": index, "text": row["message"], "expected": row["primary"], "actual": decision.primary,
            "unknown": decision.unknown, "review_reasons": decision.review_reasons,
            "missing_secondary": sorted(missing), "diagnosis": diagnosis,
            "candidates": [{"slug": c.slug, "score": c.score, "signals": c.contributions}
                           for c in decision.candidates],
        })
    print(json.dumps(audited, ensure_ascii=False, indent=2))
