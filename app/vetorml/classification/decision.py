"""Combinação dos sinais e decisão. Não executa ações: só descreve o resultado e se ele pede revisão humana.

Pontuação final por intenção: noisy-OR dos sinais ponderados por método. É uma pontuação heurística em [0, 1],
útil para ordenar e aplicar limiares; NÃO é uma probabilidade calibrada.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from vetorml.classification.catalog import UNKNOWN_SLUG, Catalog
from vetorml.classification.classifiers import Signals, noisy_or

# Peso de cada método na combinação (o quanto um sinal 1.0 daquele método sustenta a intenção sozinho).
METHOD_WEIGHTS: dict[str, float] = {
    "rules": 0.9,
    "keywords": 0.8,
    "embeddings": 0.75,
    "supervised": 0.8,
    "context": 0.35,
}
CONVERSATIONAL_PRIORITY = 0
SHORT_MESSAGE_TOKENS = 6


@dataclass(frozen=True, slots=True)
class Thresholds:
    primary: float = 0.45
    secondary: float = 0.40
    review_below: float = 0.60
    ambiguity_margin: float = 0.10
    max_secondary: int = 3
    method_min_contribution: float = 0.15

    def as_dict(self) -> dict[str, float | int]:
        return {"primary": self.primary, "secondary": self.secondary, "review_below": self.review_below,
                "ambiguity_margin": self.ambiguity_margin, "max_secondary": self.max_secondary,
                "method_min_contribution": self.method_min_contribution}


@dataclass(slots=True)
class Candidate:
    slug: str
    score: float
    contributions: dict[str, float]  # método -> peso * sinal

    @property
    def methods(self) -> list[str]:
        return sorted(self.contributions)


@dataclass(slots=True)
class Decision:
    primary: str
    primary_score: float
    secondary: list[Candidate]
    candidates: list[Candidate]
    method: str
    unknown: bool
    needs_review: bool
    review_reasons: list[str] = field(default_factory=list)


def combine(signals: dict[str, Signals], context: Signals | None, catalog: Catalog,
            message_tokens: int) -> list[Candidate]:
    """Junta os sinais por intenção. O contexto só reforça intenções não conversacionais e só pesa quando a
    mensagem atual é curta ("sim, pode ser") ou já tem algum sinal próprio para a mesma intenção."""
    out: list[Candidate] = []
    for slug, intent in catalog.intents.items():
        if slug == UNKNOWN_SLUG:
            continue
        contrib = {m: METHOD_WEIGHTS[m] * s.scores[slug] for m, s in signals.items() if s.scores.get(slug, 0) > 0}
        if context is not None and context.scores.get(slug, 0) > 0 and intent.priority > CONVERSATIONAL_PRIORITY:
            if contrib or message_tokens <= SHORT_MESSAGE_TOKENS:
                contrib["context"] = METHOD_WEIGHTS["context"] * context.scores[slug]
        if contrib:
            out.append(Candidate(slug, round(noisy_or(list(contrib.values())), 4),
                                 {k: round(v, 4) for k, v in contrib.items()}))
    out.sort(key=lambda c: (-c.score, c.slug))
    return out


def _method(candidate: Candidate, t: Thresholds) -> str:
    strong = [m for m, v in candidate.contributions.items() if v >= t.method_min_contribution and m != "context"]
    if len(strong) > 1:
        return "ensemble"
    if strong:
        return strong[0]
    return "context" if "context" in candidate.contributions else "none"


def decide(candidates: list[Candidate], catalog: Catalog, t: Thresholds, degraded: bool = False) -> Decision:
    above = [c for c in candidates if c.score >= t.primary]
    reasons: list[str] = []
    if degraded:
        reasons.append("degraded")
    if not above:
        reasons.append("unknown_intent")
        return Decision(UNKNOWN_SLUG, round(candidates[0].score, 4) if candidates else 0.0, [], candidates[:5],
                        "none", True, True, reasons)

    # Conversacional ("oi", "obrigado") só é principal se não houver intenção substantiva acima do limiar.
    substantive = [c for c in above if catalog.intents[c.slug].priority > CONVERSATIONAL_PRIORITY]
    primary = (substantive or above)[0]
    secondary = [c for c in candidates if c is not primary and c.score >= t.secondary][: t.max_secondary]

    if primary.score < t.review_below:
        reasons.append("low_score")
    rivals = [c for c in substantive if c is not primary]
    if rivals and primary.score - rivals[0].score < t.ambiguity_margin and (
            catalog.intents[rivals[0].slug].category != catalog.intents[primary.slug].category):
        reasons.append("ambiguous")
    if catalog.intents[primary.slug].review_always or any(catalog.intents[c.slug].review_always for c in secondary):
        reasons.append("sensitive_intent")
    method = _method(primary, t)
    if method == "context":
        reasons.append("context_dependent")
    return Decision(primary.slug, primary.score, secondary, candidates[:5], method, False, bool(reasons), reasons)


def decide_supervised(scores: Signals, catalog: Catalog, policy: dict[str, float],
                      baseline: list[Candidate], degraded: bool) -> Decision:
    ranked = sorted(
        (Candidate(slug, score, {"supervised": score}) for slug, score in scores.scores.items()
         if slug != UNKNOWN_SLUG),
        key=lambda item: (-item.score, item.slug),
    )
    unknown = scores.scores.get(UNKNOWN_SLUG, 0.0)
    if not ranked or ranked[0].score < policy["primary"] or unknown >= ranked[0].score:
        return Decision(UNKNOWN_SLUG, unknown, [], ranked[:5], "supervised", True, True,
                        ["unknown_intent"] + (["degraded"] if degraded else []))
    primary, *alternatives = ranked
    secondary = [item for item in alternatives if item.score >= policy["secondary"]][:3]
    reasons = []
    if primary.score < policy["review"]:
        reasons.append("low_score")
    if primary.score - max(unknown, alternatives[0].score if alternatives else 0) < policy["margin"]:
        reasons.append("ambiguous")
    if baseline and baseline[0].slug != primary.slug and baseline[0].contributions.get("rules", 0) >= 0.6:
        reasons.append("classifier_conflict")
    sensitive = {"problema_financeiro", "mensagem_irrelevante", "possivel_spam"}
    if any(item.slug in sensitive or catalog.intents[item.slug].review_always for item in [primary, *secondary]):
        reasons.append("sensitive_intent")
    if degraded:
        reasons.append("degraded")
    return Decision(primary.slug, primary.score, secondary, ranked[:5], "supervised", False, bool(reasons), reasons)
