"""Regra de evidência calibrada na VETORML-10 (sem banco)."""

import json
from pathlib import Path

from vetorml.config import Settings
from vetorml.knowledge.search import GENERIC_LEXEMES, discriminative, is_evidence

S = Settings.model_construct(search_min_similarity=0.865, search_min_similarity_lexical=0.83,
                             search_min_lexical_coverage=0.67, search_min_main_coverage=0.34,
                             search_ignore_generic_lexemes=True)
LEGACY = Settings.model_construct(search_min_similarity=0.86, search_min_similarity_lexical=0.83,
                                  search_min_lexical_coverage=0.34, search_min_main_coverage=0.0)


def test_product_name_does_not_count_as_coverage():
    # "Como gerar folha de pagamento no VetorLeads?" (VETORML-09.2, pergunta 22): sim 0,885, só "ger" casava.
    lex = discriminative(["folh", "ger", "pagament", "vetorleads"])
    assert lex == ["folh", "ger", "pagament"]
    assert not is_evidence(0.885, len(lex), 1, S)


def test_main_threshold_requires_some_coverage():
    assert is_evidence(0.88, 3, 2, S)
    assert not is_evidence(0.95, 3, 0, S)
    assert not is_evidence(0.95, 0, 0, S)  # só termos genéricos: abstém


def test_intermediate_shortcut_needs_high_coverage_and_two_terms():
    assert is_evidence(0.84, 3, 3, S)
    assert not is_evidence(0.84, 3, 1, S)
    assert not is_evidence(0.86, 1, 1, S)  # "Como ajusto isso?" → {ajust}


def test_generic_list_matches_benchmark():
    bench = json.loads((Path(__file__).resolve().parents[1] / "eval" / "vetorleads-manual-benchmark.json").read_text())
    assert set(bench["generic_lexemes"]) == GENERIC_LEXEMES


def test_default_profile_keeps_previous_rule():
    d = Settings.model_fields
    assert (d["search_min_similarity"].default, d["search_min_lexical_coverage"].default,
            d["search_min_main_coverage"].default, d["search_ignore_generic_lexemes"].default) == (0.86, 0.34, 0.0, False)
    assert is_evidence(0.95, 3, 0, LEGACY)  # regra 09.2: similaridade alta basta
    assert is_evidence(0.84, 3, 2, LEGACY)
    assert not is_evidence(0.84, 3, 1, LEGACY)  # 0,33 < 0,34
    assert not is_evidence(0.84, 1, 1, LEGACY)
