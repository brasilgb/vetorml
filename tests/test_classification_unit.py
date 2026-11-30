"""VETORML-03: testes de código do motor de classificação. Sem banco, sem modelo (embeddings simulados)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np
import pytest

from vetorml.classification.catalog import UNKNOWN_SLUG, Catalog, Example, Intent, Rule, resolve
from vetorml.classification.classifiers import EmbeddingClassifier, KeywordClassifier, Message, _VectorCache, keyword_regex
from vetorml.classification.decision import Thresholds
from vetorml.classification.engine import classify
from vetorml.classification.text import is_negated, normalize

ROOT = Path(__file__).resolve().parents[1]
SEED = json.loads((ROOT / "migrations/data/0003_intent_catalog.json").read_text(encoding="utf-8"))
EXPECTED_SLUGS = {
    "saudacao", "despedida", "interesse_comercial", "consulta_preco", "solicitacao_demonstracao",
    "solicitacao_orcamento", "duvida_produto", "suporte_tecnico", "problema_financeiro", "reclamacao",
    "solicitacao_cancelamento", "atendimento_humano", "mensagem_promocional", "possivel_spam",
    "mensagem_irrelevante", UNKNOWN_SLUG,
}


def seed_intents(scope: str = "global", id_offset: int = 0) -> list[Intent]:
    out: list[Intent] = []
    rid = eid = 0
    for n, item in enumerate(SEED["intents"], start=1):
        rules = []
        for kind, key in (("keyword", "keywords"), ("regex", "patterns")):
            for r in item[key]:
                rid += 1
                rules.append(Rule(rid, kind, r["pattern"], r["weight"], r.get("negatable", False)))
        examples = []
        for text in item["examples"]:
            eid += 1
            examples.append(Example(eid, text))
        out.append(Intent(n + id_offset, item["slug"], item["name"], item["category"], scope, item["priority"],
                          item.get("review_always", False), rules=rules, examples=examples))
    return out


@pytest.fixture(scope="module")
def catalog() -> Catalog:
    return resolve(seed_intents(), "whatsapp")


# ---------------------------------------------------------------- catálogo inicial


def test_seed_has_required_intents_and_valid_rules() -> None:
    slugs = [i["slug"] for i in SEED["intents"]]
    assert set(slugs) == EXPECTED_SLUGS and len(slugs) == len(set(slugs))
    for item in SEED["intents"]:
        assert re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", item["slug"])
        for r in item["patterns"]:
            re.compile(r["pattern"])
            assert len(r["pattern"]) <= 300
        for r in item["keywords"] + item["patterns"]:
            assert 0 < r["weight"] <= 1
        for k in item["keywords"]:
            assert k["pattern"] == normalize(k["pattern"].rstrip("*")) + ("*" if k["pattern"].endswith("*") else "")
        if item["slug"] != UNKNOWN_SLUG:
            assert len(item["examples"]) >= 5


# ---------------------------------------------------------------- texto


def test_normalize_accents_abbreviations_and_urls() -> None:
    assert normalize("Olá, VC tem ORÇAMENTO?? https://x.y/z") == "ola voce tem orcamento url"
    assert normalize("Não consigo") == "nao consigo"


def test_keyword_word_boundary_and_stem() -> None:
    assert keyword_regex("oi").search("oi tudo bem")
    assert not keyword_regex("oi").search("dezoito")
    assert keyword_regex("preco*").search("quais os precos")
    assert not keyword_regex("demo").search("demora muito")


def test_negation_window() -> None:
    text = normalize("eu não tenho interesse")
    assert is_negated(text, text.index("tenho"))
    text = normalize("não sei bem mas tenho interesse")
    assert not is_negated(text, text.index("tenho"))


# ---------------------------------------------------------------- regras (sem embeddings)

RULE_CASES = [
    ("Olá, bom dia!", "saudacao"),
    ("Oi, quanto custa o sistema?", "consulta_preco"),
    ("Qual o valor da mensalidade?", "consulta_preco"),
    ("Quero agendar uma demonstração", "solicitacao_demonstracao"),
    ("Podem me mandar um orçamento?", "solicitacao_orcamento"),
    ("Tenho interesse em contratar", "interesse_comercial"),
    ("O sistema emite nota fiscal?", "duvida_produto"),
    ("Não consigo acessar minha conta, dá erro", "suporte_tecnico"),
    ("Fui cobrado duas vezes no cartão", "problema_financeiro"),
    ("Isso é um absurdo, vou no Procon", "reclamacao"),
    ("Quero cancelar minha assinatura", "solicitacao_cancelamento"),
    ("Quero falar com um atendente", "atendimento_humano"),
    ("Ganhe dinheiro fácil, clique aqui", "possivel_spam"),
    ("Oferta imperdível, aproveite só hoje", "mensagem_promocional"),
    ("kkkkkk", "mensagem_irrelevante"),
    ("Obrigado, até mais!", "despedida"),
    ("vc tem orc pra 3 lojas?", "solicitacao_orcamento"),
]


@pytest.mark.parametrize(("text", "expected"), RULE_CASES)
def test_rules_primary_intent(catalog: Catalog, text: str, expected: str) -> None:
    out = classify(catalog, text, "whatsapp", embedder=None, embeddings_expected=False)
    assert out.decision.primary == expected, out.decision.candidates


def test_multiple_intents(catalog: Catalog) -> None:
    out = classify(catalog, "Bom dia! Quanto custa e vocês têm período de teste grátis?", "whatsapp",
                   embeddings_expected=False)
    slugs = {out.decision.primary, *(c.slug for c in out.decision.secondary)}
    assert {"consulta_preco", "solicitacao_demonstracao", "saudacao"} <= slugs
    assert out.decision.primary != "saudacao"  # conversacional não vence intenção substantiva


def test_negated_interest_is_not_interest(catalog: Catalog) -> None:
    out = classify(catalog, "não tenho interesse", "whatsapp", embeddings_expected=False)
    assert out.decision.primary != "interesse_comercial"


def test_unknown_intent_needs_review(catalog: Catalog) -> None:
    out = classify(catalog, "a reunião do condomínio é na quinta", "whatsapp", embeddings_expected=False)
    d = out.decision
    assert d.unknown and d.primary == UNKNOWN_SLUG and d.needs_review and "unknown_intent" in d.review_reasons
    assert d.method == "none"


def test_sensitive_intent_needs_review(catalog: Catalog) -> None:
    d = classify(catalog, "Quero cancelar o meu plano", "whatsapp", embeddings_expected=False).decision
    assert d.primary == "solicitacao_cancelamento" and "sensitive_intent" in d.review_reasons


def test_degraded_mode_flagged(catalog: Catalog) -> None:
    d = classify(catalog, "quanto custa?", "whatsapp", embedder=None, embeddings_expected=True).decision
    assert d.primary == "consulta_preco" and "degraded" in d.review_reasons


def test_context_short_reply(catalog: Catalog) -> None:
    d = classify(catalog, "sim, pode ser amanhã", "webchat",
                 context=["Quer agendar uma demonstração do sistema?"], embeddings_expected=False).decision
    assert "solicitacao_demonstracao" in {c.slug for c in d.candidates}
    # Só o contexto: abaixo do limiar, segue desconhecida e vai para revisão.
    assert d.needs_review


def test_context_does_not_override_long_unrelated_message(catalog: Catalog) -> None:
    d = classify(catalog, "o sistema está dando erro ao salvar a venda desde ontem", "webchat",
                 context=["Quer cancelar o plano?"], embeddings_expected=False).decision
    assert d.primary == "suporte_tecnico"
    assert "solicitacao_cancelamento" not in {c.slug for c in d.candidates}


def test_score_bounds_and_method(catalog: Catalog) -> None:
    d = classify(catalog, "quanto custa? me passa a tabela de preços", "whatsapp", embeddings_expected=False).decision
    assert 0 < d.primary_score <= 1
    assert d.method in {"rules", "keywords", "ensemble"}


# ---------------------------------------------------------------- escopo e canal


def test_scope_precedence_and_unknown_reserved() -> None:
    glob = seed_intents("global")
    tenant_override = Intent(1000, "consulta_preco", "Preço (tenant)", "comercial", "tenant", active=False)
    tenant_unknown = Intent(1001, UNKNOWN_SLUG, "x", "x", "tenant")
    app_only = Intent(1002, "agendamento", "Agendamento", "comercial", "application",
                      rules=[Rule(9999, "keyword", "agendar horario", 0.9)])
    cat = resolve([*glob, tenant_override, tenant_unknown, app_only], "whatsapp")
    assert "consulta_preco" not in cat.intents  # desativada pelo tenant
    assert cat.intents[UNKNOWN_SLUG].scope == "global"
    assert cat.intents["agendamento"].scope == "application"


def test_channel_filter_and_only() -> None:
    restricted = Intent(2000, "so_email", "Só e-mail", "suporte", "tenant", channels=("email",),
                        rules=[Rule(1, "keyword", "fatura", 0.9)])
    cat = resolve([*seed_intents(), restricted], "whatsapp", only={"consulta_preco"})
    assert set(cat.intents) == {"consulta_preco", UNKNOWN_SLUG}
    assert "so_email" in resolve([restricted], "email").intents


def test_catalog_revision_changes_with_rules() -> None:
    a = resolve(seed_intents(), "whatsapp").revision
    intents = seed_intents()
    intents[0].rules.append(Rule(99999, "keyword", "salve", 0.5))
    assert resolve(intents, "whatsapp").revision != a


# ---------------------------------------------------------------- embeddings simulados


class FakeEmbedder:
    """Vetor por palavra-chave: textos que compartilham 'tema' ficam próximos."""

    TOPICS = ("preco", "cancel", "erro", "demo")

    def __init__(self) -> None:
        self.calls = 0

    def embed_queries(self, texts: list[str]) -> np.ndarray:
        self.calls += 1
        out = []
        for t in texts:
            n = normalize(t)
            v = np.array([1.0 if k in n else 0.0 for k in self.TOPICS] + [0.2], dtype=np.float32)
            out.append(v / np.linalg.norm(v))
        return np.vstack(out)


def test_embedding_classifier_ramp_and_cache() -> None:
    intent = Intent(1, "consulta_preco", "Preço", "comercial", "global",
                    examples=[Example(1, "qual o preco"), Example(2, "preco do plano")])
    cat = resolve([intent], "webchat")
    fake = FakeEmbedder()
    cache = _VectorCache()
    clf = EmbeddingClassifier(fake, 0.5, 0.9, cache=cache)
    sig = clf.score(Message.build("me fala o preco", "webchat"), cat)
    assert sig.scores["consulta_preco"] == pytest.approx(1.0)
    assert clf.similarities["consulta_preco"] > 0.9
    EmbeddingClassifier(fake, 0.5, 0.9, cache=cache).score(Message.build("outro preco", "webchat"), cat)
    assert fake.calls == 3  # 2 consultas + 1 lote de exemplos (cacheado na segunda vez)
    with pytest.raises(ValueError):
        EmbeddingClassifier(fake, 0.9, 0.5)


def test_engine_with_embeddings_only_intent() -> None:
    """Intenção de tenant sem regras, só exemplos: reconhecida pelos embeddings."""
    intent = Intent(1, "pedido_demo_tenant", "Demo", "comercial", "tenant",
                    examples=[Example(1, "quero uma demo"), Example(2, "agendar demo")])
    unknown = Intent(2, UNKNOWN_SLUG, "Desconhecida", "indefinida", "global", priority=0)
    out = classify(resolve([intent, unknown], "webchat"), "posso ver uma demo?", "webchat", embedder=FakeEmbedder(),
                   embedding_low=0.5, embedding_high=0.9)
    assert out.decision.primary == "pedido_demo_tenant"
    assert out.decision.method == "embeddings" and not out.degraded


def test_embedder_failure_falls_back_to_rules(catalog: Catalog) -> None:
    class Broken:
        def embed_queries(self, texts: list[str]) -> np.ndarray:
            raise RuntimeError("modelo indisponível")

    out = classify(catalog, "quanto custa?", "whatsapp", embedder=Broken())
    assert out.degraded and out.decision.primary == "consulta_preco" and "degraded" in out.decision.review_reasons


def test_thresholds_are_configurable(catalog: Catalog) -> None:
    strict = Thresholds(primary=0.99, secondary=0.99)
    assert classify(catalog, "quanto custa?", "whatsapp", thresholds=strict, embeddings_expected=False).decision.unknown


def test_keyword_classifier_reports_matches_not_text(catalog: Catalog) -> None:
    sig = KeywordClassifier().score(Message.build("quero cancelar", "whatsapp"), catalog)
    assert sig.matches["solicitacao_cancelamento"] == ["cancelar"]


# ---------------------------------------------------------------- contrato da API e permissões (sem banco)


def test_permissions_match_migration() -> None:
    import importlib.util

    from vetorml.auth import PERMISSIONS

    spec = importlib.util.spec_from_file_location("m0003", ROOT / "migrations/versions/0003_classification.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert {p for p in PERMISSIONS if not p.startswith("decisions:")} == set(mod.KNOWLEDGE_PERMS + mod.CLASSIFICATION_PERMS)
    assert mod.VERSION_CONFIG["engine"] == __import__("vetorml.classification.engine", fromlist=["x"]).ENGINE_VERSION
    assert set(mod.VERSION_CONFIG["thresholds"]) == set(Thresholds.__dataclass_fields__)


def test_rate_limit_groups() -> None:
    from vetorml.ratelimit import _limit_for

    assert _limit_for("classification:classify")[0] == "classify"
    assert _limit_for("classification:write")[0] == "write"
    assert _limit_for("classification:feedback")[0] == "write"
    assert _limit_for("classification:read")[0] == "read"
    assert _limit_for("knowledge:manage")[0] == "write"


def test_api_schemas() -> None:
    from pydantic import ValidationError

    from vetorml.api.classification import ClassifyIn, IntentIn, KeywordIn

    assert KeywordIn(pattern="  Orçamento* ").pattern == "orcamento*"
    with pytest.raises(ValidationError):
        KeywordIn(pattern="!*")
    with pytest.raises(ValidationError):
        ClassifyIn(message="x" * 2001)
    with pytest.raises(ValidationError):
        ClassifyIn(message="oi", channel="WhatsApp Business")
    with pytest.raises(ValidationError):
        ClassifyIn(message="oi", context=[{"text": "a"}] * 11)
    with pytest.raises(ValidationError):
        IntentIn(slug="x", name="x", category="x", scope="global")


def test_routes_registered() -> None:
    from vetorml.main import app

    paths = app.openapi()["paths"]
    for p in ("/v1/classification/classify", "/v1/classification/intents", "/v1/classification/intents/{intent_id}",
              "/v1/classification/intents/{intent_id}/examples", "/v1/classification/intents/{intent_id}/keywords",
              "/v1/classification/feedback", "/v1/classification/results/{trace_id}"):
        assert p in paths, p
