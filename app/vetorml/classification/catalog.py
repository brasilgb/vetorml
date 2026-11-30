"""Catálogo efetivo de intenções para um (aplicação, tenant, canal): estruturas puras, sem banco.

Precedência por slug: tenant > aplicação > global. Uma intenção mais específica substitui a menos específica de
mesmo slug (inclusive para desativá-la). `intencao_desconhecida` é reservada e não pode ser substituída.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

UNKNOWN_SLUG = "intencao_desconhecida"
SCOPE_RANK = {"global": 0, "application": 1, "tenant": 2}
RULE_KINDS = ("keyword", "regex")
MAX_REGEX_LENGTH = 300


@dataclass(frozen=True, slots=True)
class Rule:
    id: int
    kind: str  # keyword | regex
    pattern: str
    weight: float
    negatable: bool = False
    channels: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class Example:
    id: int
    text: str


@dataclass(slots=True)
class Intent:
    id: int
    slug: str
    name: str
    category: str
    scope: str
    priority: int = 1
    review_always: bool = False
    active: bool = True
    channels: tuple[str, ...] | None = None
    revision: str = ""  # marca de atualização (updated_at) usada na revisão do catálogo
    rules: list[Rule] = field(default_factory=list)
    examples: list[Example] = field(default_factory=list)

    def allows(self, channel: str) -> bool:
        return self.channels is None or channel in self.channels


@dataclass(slots=True)
class Catalog:
    intents: dict[str, Intent]
    revision: str

    def get(self, slug: str) -> Intent | None:
        return self.intents.get(slug)


def resolve(candidates: list[Intent], channel: str, only: set[str] | None = None) -> Catalog:
    """Aplica a precedência por escopo, remove inativas, filtra canal e (opcionalmente) slugs pedidos."""
    chosen: dict[str, Intent] = {}
    for intent in sorted(candidates, key=lambda i: (SCOPE_RANK[i.scope], i.id)):
        if intent.slug == UNKNOWN_SLUG and intent.scope != "global":
            continue
        chosen[intent.slug] = intent  # o escopo mais específico vence
    effective = {
        slug: i for slug, i in chosen.items()
        if i.active and i.allows(channel) and (only is None or slug in only or slug == UNKNOWN_SLUG)
    }
    digest = hashlib.sha256()
    for slug in sorted(effective):
        i = effective[slug]
        rule_ids = ",".join(str(r.id) for r in sorted(i.rules, key=lambda r: r.id))
        example_ids = ",".join(str(e.id) for e in sorted(i.examples, key=lambda e: e.id))
        digest.update(f"{slug}:{i.id}:{i.revision}:{rule_ids}:{example_ids};".encode())
    return Catalog(intents=effective, revision=digest.hexdigest()[:16])
