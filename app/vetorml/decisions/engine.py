from __future__ import annotations

from collections.abc import Callable
from string import Template
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vetorml.auth import SLUG_PATTERN

Strategy = Literal[
    "direct_response", "knowledge_response", "request_clarification", "generative_response",
    "suggest_action", "human_handoff", "no_action",
]
Slug = Annotated[str, Field(pattern=SLUG_PATTERN)]
Channel = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")]
DEFAULT_ORDER: tuple[Strategy, ...] = (
    "direct_response", "knowledge_response", "suggest_action", "request_clarification",
    "generative_response", "human_handoff", "no_action",
)
VARIABLES = frozenset({"application", "tenant_id", "intent", "channel", "language"})


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intents: set[Slug] = Field(default_factory=set, max_length=50)
    channels: set[Channel] = Field(default_factory=set, max_length=20)
    strategies: list[Strategy] = Field(default_factory=lambda: list(DEFAULT_ORDER), min_length=1, max_length=7)
    min_score: float = Field(default=0.6, ge=0, le=1)
    allow_generative: bool = False
    require_review: bool = False
    actions: set[Slug] = Field(default_factory=set, max_length=30)

    def matches(self, intent: str, channel: str) -> bool:
        return (not self.intents or intent in self.intents) and (not self.channels or channel in self.channels)


class ApprovedTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent: Slug
    language: str = Field(default="pt-BR", pattern=r"^[a-z]{2,3}(?:-[A-Z]{2})?$")
    content: str = Field(min_length=1, max_length=2000)
    variables: set[Slug] = Field(default_factory=set, max_length=len(VARIABLES))

    @model_validator(mode="after")
    def validate_variables(self) -> ApprovedTemplate:
        template = Template(self.content)
        if not template.is_valid() or set(template.get_identifiers()) != self.variables or not self.variables <= VARIABLES:
            raise ValueError("Variáveis inválidas ou divergentes do template.")
        return self

    def render(self, values: dict[str, str]) -> str | None:
        if not self.variables <= values.keys():
            return None
        return Template(self.content).substitute(values)


class Reference(BaseModel):
    base_id: int
    document_id: int
    version: int
    chunk_id: int
    score: float


class Resolution(BaseModel):
    strategy: Strategy
    reason: str
    response: str | None = None
    actions: list[str] = Field(default_factory=list)
    references: list[Reference] = Field(default_factory=list)
    needs_review: bool = False
    used_generative: bool = False


class IntentSignal(Protocol):
    @property
    def slug(self) -> str: ...

    @property
    def score(self) -> float: ...


class DecisionEngine:
    def evaluate(
        self, *, intent: IntentSignal, review_reasons: list[str], channel: str,
        handoff_requested: bool, policies: list[Policy], mandatory: list[Policy],
        approved_response: str | None, recover: Callable[[], list[Reference]],
        generate: Callable[[list[Reference]], str | None],
        action_catalog: set[str], can_suggest: bool, can_generate: bool, can_read_knowledge: bool,
            can_clarify: bool, related_intents: tuple[str, ...] = (),
    ) -> Resolution:
        selected = next((p for p in policies if p.matches(intent.slug, channel)), Policy())
        constraints = [p for p in mandatory if any(p.matches(slug, channel) for slug in (intent.slug, *related_intents))]
        protected = handoff_requested or intent.slug == "atendimento_humano" or "sensitive_intent" in review_reasons
        if protected or selected.require_review or any(p.require_review for p in constraints):
            return Resolution(strategy="human_handoff", reason="revisao_obrigatoria", needs_review=True)

        reliable = not review_reasons and intent.score >= max(p.min_score for p in [selected, *constraints])
        allowed = set(selected.strategies)
        actions = selected.actions & action_catalog
        for constraint in constraints:
            allowed.intersection_update(constraint.strategies)
            actions.intersection_update(constraint.actions)
        evidence: list[Reference] | None = None
        for strategy in selected.strategies:
            if strategy not in allowed:
                continue
            if strategy in ("knowledge_response", "generative_response") and can_read_knowledge and reliable:
                if evidence is None:
                    evidence = recover()
                if evidence and strategy == "knowledge_response":
                    return Resolution(strategy=strategy, reason="evidencia_recuperada", references=evidence,
                                      response="Encontrei evidências nos documentos indicados nas referências.")
                if evidence and can_generate and selected.allow_generative and all(p.allow_generative for p in constraints):
                    response = generate(evidence)
                    if response:
                        return Resolution(strategy=strategy, reason="composicao_com_evidencia", response=response,
                                          references=evidence, used_generative=True)
            if strategy == "direct_response" and reliable and approved_response:
                return Resolution(strategy=strategy, reason="template_aprovado", response=approved_response)
            if strategy == "suggest_action" and reliable and can_suggest and actions:
                return Resolution(strategy=strategy, reason="acao_prevista_em_politica", actions=sorted(actions),
                                  references=evidence or [], needs_review=True)
            if strategy == "request_clarification" and can_clarify and not evidence:
                return Resolution(strategy=strategy, reason="informacao_insuficiente",
                                  response="Pode dar mais detalhes sobre o que você precisa?",
                                  needs_review=bool(set(review_reasons) - {"unknown_intent"}))
            if strategy == "human_handoff":
                return Resolution(strategy=strategy, reason="encaminhamento_por_politica", needs_review=True)
            if strategy == "no_action":
                break
        return Resolution(strategy="no_action", reason="nenhuma_estrategia_aplicavel", needs_review=not reliable or bool(evidence))
