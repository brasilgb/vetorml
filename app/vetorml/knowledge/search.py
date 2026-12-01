"""Busca híbrida: vetorial (pgvector, cosseno) + textual (FTS português sem acentos), combinadas por
Reciprocal Rank Fusion (RRF, k=60).

Busca vetorial EXATA (sem HNSW) nesta etapa: com o volume inicial (milhares de fragmentos) a varredura é de poucos
milissegundos, tem recall de 100% e aplica os filtros de base/tenant antes do ranking. HNSW passa a valer a pena
acima de ~100 mil fragmentos ativos (ver docs/VETORML-02.md, seção de índices).

Similaridade de cosseno NÃO é probabilidade de acerto. A decisão de evidência usa limiares calibrados no conjunto de
avaliação e a cobertura lexical; abaixo deles a resposta declara ausência de evidência.
"""

from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from vetorml.config import Settings
from vetorml.knowledge.embeddings import CANDIDATES, OnnxEmbeddingProvider, get_provider
from vetorml.knowledge.query import applications_of, understand
from vetorml.models import EmbeddingModel

RRF_K = 60
Mode = Literal["hybrid", "vector", "text"]

_model_lock = threading.Lock()


class ModelUnavailable(RuntimeError):
    pass


def load_provider(settings: Settings) -> OnnxEmbeddingProvider:
    with _model_lock:
        return get_provider(settings.embedding_model, str(settings.model_dir), settings.embed_threads)


def check_active(model: EmbeddingModel | None, provider: OnnxEmbeddingProvider) -> EmbeddingModel:
    spec = provider.spec
    if model is None or (model.name, model.revision, model.artifact_sha256, model.dimension) != (
        spec.key, spec.revision, spec.onnx_sha256, spec.dimension
    ):
        raise ModelUnavailable("modelo carregado difere do modelo ativo")
    return model


@dataclass(slots=True)
class Hit:
    chunk_id: int
    content: str
    section: str | None
    page: int | None
    ordinal: int
    document_id: int
    document_title: str
    external_id: str | None
    source: str
    source_uri: str | None
    version: int
    version_id: int
    knowledge_base_id: int
    knowledge_base_slug: str
    knowledge_base_scope: str
    vector_similarity: float
    text_rank: float | None
    lexical_coverage: float
    vector_position: int | None
    text_position: int | None
    score: float = 0.0
    evidence: bool = False


@dataclass(slots=True)
class SearchOutcome:
    hits: list[Hit]
    no_evidence: bool
    candidates: int
    top_similarity: float | None
    embed_ms: float
    db_ms: float
    model: EmbeddingModel
    lexemes: list[str] = field(default_factory=list)


_SQL = text("""
WITH q AS (
    SELECT CAST(:qv AS public.vector) AS v,
           CASE WHEN cardinality(CAST(:lex AS text[])) = 0 THEN NULL
                ELSE to_tsquery('simple', (SELECT string_agg(quote_literal(l), ' | ') FROM unnest(CAST(:lex AS text[])) l))
           END AS tq
),
eligible AS (
    SELECT c.id, c.embedding, c.tsv
      FROM vetorml.knowledge_chunks c
      JOIN vetorml.knowledge_documents d
        ON d.id = c.document_id AND d.current_version_id = c.document_version_id AND d.deleted_at IS NULL
     WHERE c.active AND c.embedding_model_id = :mid AND c.knowledge_base_id = ANY(CAST(:kbs AS bigint[]))
),
vec AS (
    SELECT e.id, row_number() OVER (ORDER BY e.embedding <=> q.v) AS pos
      FROM eligible e, q WHERE :use_vec
     ORDER BY e.embedding <=> q.v LIMIT :n
),
txt AS (
    SELECT e.id, ts_rank_cd(e.tsv, q.tq, 32) AS rank,
           row_number() OVER (ORDER BY ts_rank_cd(e.tsv, q.tq, 32) DESC, e.id) AS pos
      FROM eligible e, q WHERE :use_txt AND q.tq IS NOT NULL AND e.tsv @@ q.tq
     ORDER BY rank DESC, e.id LIMIT :n
),
ids AS (SELECT id FROM vec UNION SELECT id FROM txt)
SELECT c.id, c.content, c.section, c.page, c.ordinal, c.document_id, d.title, d.external_id, d.source, d.source_uri,
       v.version, v.id AS version_id, b.id AS kb_id, b.slug AS kb_slug, b.scope AS kb_scope,
       1 - (c.embedding <=> q.v) AS similarity, txt.rank AS text_rank, vec.pos AS vec_pos, txt.pos AS txt_pos,
       ARRAY(SELECT l FROM unnest(CAST(:lex AS text[])) l WHERE l = ANY(tsvector_to_array(c.tsv))) AS lex_matched,
       CASE WHEN :use_title THEN ARRAY(
           SELECT l FROM unnest(CAST(:lex AS text[])) l
            WHERE l = ANY(tsvector_to_array(to_tsvector('vetorml.pt_unaccent', d.title || ' ' || coalesce((
                  SELECT string_agg(k, ' ') FROM jsonb_array_elements_text(
                      CASE WHEN jsonb_typeof(d.metadata -> 'keywords') = 'array' THEN d.metadata -> 'keywords'
                           ELSE '[]'::jsonb END) k), ''))))) END AS title_matched,
       cardinality(tsvector_to_array(to_tsvector('vetorml.pt_unaccent', d.title))) AS title_lexemes,
       ARRAY(SELECT l FROM unnest(CAST(:lex AS text[])) l
              WHERE :use_title AND l = ANY(tsvector_to_array(to_tsvector('vetorml.pt_unaccent', d.title)))) AS title_only
  FROM ids
  JOIN vetorml.knowledge_chunks c ON c.id = ids.id
  JOIN vetorml.knowledge_documents d ON d.id = c.document_id
  JOIN vetorml.knowledge_document_versions v ON v.id = c.document_version_id
  JOIN vetorml.knowledge_bases b ON b.id = c.knowledge_base_id
  CROSS JOIN q
  LEFT JOIN vec ON vec.id = c.id
  LEFT JOIN txt ON txt.id = c.id
""")


MIN_LEXEMES_FOR_LEXICAL_SUPPORT = 2

# Termos que não discriminam o assunto: nome do produto, advérbios e verbos auxiliares, abreviações comuns. Sem
# isso, "Como gerar folha de pagamento no VetorLeads?" ganhava cobertura pelo nome do produto (VETORML-09.2/10).
# Mantido igual a "generic_lexemes" de eval/vetorleads-manual-benchmark.json.
GENERIC_LEXEMES = frozenset({
    "vetorleads", "vetorml", "onde", "faz", "fac", "pod", "poss", "qua", "ja", "sao", "nao", "tod", "vej", "ver",
    "fic", "usar", "uso", "ter", "precis", "mostr", "cm", "d", "oq", "pro", "qto", "agor", "exist", "sistem",
})


def discriminative(lexemes: list[str]) -> list[str]:
    return [x for x in lexemes if x not in GENERIC_LEXEMES]


def lexical_support(lexemes: int, hits: int, settings: Settings) -> bool:
    """Apoio lexical ao atalho de similaridade intermediária (VETORML-09.2).

    Uma pergunta que só tem um termo útil ("Como ajusto isso?" → ajust) teria cobertura 1,0 com qualquer trecho
    que contenha esse termo: a cobertura não discrimina. Nesses casos vale só o limiar vetorial principal.
    """
    return (lexemes >= MIN_LEXEMES_FOR_LEXICAL_SUPPORT
            and hits / lexemes >= settings.search_min_lexical_coverage)


def is_evidence(similarity: float, lexemes: int, hits: int, settings: Settings) -> bool:
    """Regra de evidência do modo híbrido/vetorial (VETORML-10).

    A similaridade do e5-small fica entre 0,84 e 0,89 tanto para perguntas do manual quanto para funcionalidades
    inexistentes ou próximas ("controlar estoque no VetorLeads"); sozinha ela não separa os dois grupos. Por isso
    o limiar principal também exige que parte dos termos discriminativos esteja no fragmento, e o atalho de
    similaridade intermediária exige cobertura alta.
    """
    coverage = hits / lexemes if lexemes else 0.0
    if similarity >= settings.search_min_similarity and (
            settings.search_min_main_coverage == 0 or coverage >= settings.search_min_main_coverage):
        return True
    return similarity >= settings.search_min_similarity_lexical and lexical_support(lexemes, hits, settings)


def search(session: Session, settings: Settings, provider: OnnxEmbeddingProvider, base_ids: list[int], query: str,
           top_k: int, mode: Mode, include_below_threshold: bool) -> SearchOutcome:
    model = check_active(session.scalar(select(EmbeddingModel).where(EmbeddingModel.active.is_(True))), provider)
    expand = settings.search_query_expansion
    t_db = time.perf_counter()
    if expand:
        # VETORML-13: normalização, correção pelo vocabulário das bases e sinônimos da aplicação.
        understood = understand(session, query, base_ids, applications_of(session, base_ids),
                                settings.search_typo_correction)
        query_text, groups, weights = understood.text, understood.groups, understood.weights
    else:
        lex0: list[str] = list(session.scalar(
            text("SELECT tsvector_to_array(to_tsvector('vetorml.pt_unaccent', :q))"), {"q": query}) or [])
        query_text, groups = query, [(x,) for x in lex0]
        weights = [1.0] * len(groups)
    db_ms = (time.perf_counter() - t_db) * 1000

    t0 = time.perf_counter()
    qv = provider.embed_query(query_text)
    embed_ms = (time.perf_counter() - t0) * 1000

    lexemes = [g[0] for g in groups]
    alternatives = list(dict.fromkeys(x for g in groups for x in g))
    t0 = time.perf_counter()
    rows = session.execute(_SQL, {
        "qv": "[" + ",".join(f"{float(x):.7g}" for x in qv) + "]",
        "lex": alternatives, "mid": model.id, "kbs": base_ids, "n": settings.search_candidates,
        "use_vec": mode != "text", "use_txt": mode != "vector", "use_title": expand,
    }).all() if base_ids else []
    db_ms += (time.perf_counter() - t0) * 1000

    generic = GENERIC_LEXEMES if settings.search_ignore_generic_lexemes else frozenset()
    weight_of = {g[0]: w for g, w in zip(groups, weights, strict=True)}
    useful = [g for g in {g[0]: g for g in groups}.values() if g[0] not in generic]
    useful_weight = sum(weight_of[g[0]] for g in useful)
    hits: list[Hit] = []
    for r in rows:
        matched = set(r.lex_matched)
        in_title = set(r.title_matched or ())
        if expand:
            matched |= in_title
        lex_hits = sum(1 for g in useful if matched.intersection(g))
        coverage = (lex_hits / len(useful)) if useful else 0.0
        h = Hit(r.id, r.content, r.section, r.page, r.ordinal, r.document_id, r.title, r.external_id, r.source,
                r.source_uri, r.version, r.version_id, r.kb_id, r.kb_slug, r.kb_scope, round(float(r.similarity), 4),
                round(float(r.text_rank), 4) if r.text_rank is not None else None, round(coverage, 3),
                r.vec_pos, r.txt_pos)
        h.score = round((1 / (RRF_K + h.vector_position) if h.vector_position else 0.0)
                        + (1 / (RRF_K + h.text_position) if h.text_position else 0.0), 6)
        if expand and useful and useful_weight > 0 and settings.search_title_weight > 0:
            # Título e palavras-chave do documento (estilo BM25F): termos raros pesam mais (IDF) e um título focado
            # ("WhatsApp da empresa") vale mais que um título que lista vários assuntos.
            title_cov = sum(weight_of[g[0]] for g in useful if in_title.intersection(g)) / useful_weight
            only = set(r.title_only or ())
            precision = min(1.0, sum(1 for g in useful if only.intersection(g)) / max(1, r.title_lexemes or 1))
            h.score = round(h.score + settings.search_title_weight * title_cov * (0.75 + 0.25 * precision), 6)
        if mode == "text":
            h.evidence = h.text_position is not None and coverage >= settings.search_min_lexical_coverage
        else:
            h.evidence = is_evidence(h.vector_similarity, len(useful), lex_hits, settings)
        hits.append(h)

    if mode == "vector":
        hits.sort(key=lambda h: -h.vector_similarity)
    elif mode == "text":
        hits.sort(key=lambda h: (-(h.text_rank or 0.0), h.chunk_id))
    else:
        hits.sort(key=lambda h: (-h.score, -h.vector_similarity))

    evidence = [h for h in hits if h.evidence]
    selected = (hits if include_below_threshold else evidence)[:top_k]
    top_sim = max((h.vector_similarity for h in hits), default=None)
    return SearchOutcome(selected, not evidence, len(hits), top_sim, round(embed_ms, 1), round(db_ms, 1), model,
                         lexemes)


def query_hash(query: str) -> str:
    return hashlib.sha256(query.encode("utf-8")).hexdigest()


__all__ = ["CANDIDATES", "Hit", "ModelUnavailable", "SearchOutcome", "load_provider", "query_hash", "search"]
