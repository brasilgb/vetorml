"""Benchmark da busca híbrida sobre o Manual do VetorLeads (VETORML-10).

Três etapas, todas reprodutíveis:

  collect   Dentro da imagem do VetorML (acesso ao banco com o papel da API): roda a busca em processo, sem limiar,
            e grava as features de cada candidato (similaridade, termos casados, posições, capítulo do trecho).
  simulate  Fora do banco (python puro): aplica uma regra de evidência às features e mede a partição pedida.
            É assim que a calibração é feita sem tocar a partição final.
  api       Dentro da imagem, contra a API real (HTTP + credencial restrita): mede a regra em produção e a latência.

A partição calibração/final é sha256(seed:id) e vem do próprio arquivo do benchmark; ninguém escolhe à mão.

Uso (a partir de gateway/vetorml):
  docker compose --env-file .env run --rm --no-deps -T -v "$PWD/eval:/eval:ro" -v <saida>:/out api \
      python /eval/hybrid_benchmark.py collect --out /out/features.json
  python3 eval/hybrid_benchmark.py simulate --features <saida>/features.json --split calibration
  docker compose ... api python /eval/hybrid_benchmark.py inproc --out /out/inproc.json   (regra do código + env)
  cat secrets/<cliente>.token | docker compose ... api python /eval/hybrid_benchmark.py api \
      --url http://api:8000 --tenant vetorml08-test --out /out/api.json
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import statistics
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BENCH = HERE / "vetorleads-manual-benchmark.json"
SUBSECTIONS = {"Objetivo", "Pré-requisitos", "Passo a passo", "Exemplos", "Cuidados"}
RRF_K = 60

# Regra em produção na VETORML-09.2 (config.py + search.lexical_support).
BASELINE = {"min_sim": 0.86, "min_sim_lex": 0.83, "min_cov": 0.34, "min_lexemes": 2, "ignore_generic": False,
            "main_min_cov": 0.0, "prefix_min": 0}


def load_bench() -> dict:
    return json.loads(BENCH.read_text(encoding="utf-8"))


def split_of(bench: dict, qid: str) -> str:
    h = int(hashlib.sha256(f"{bench['split_seed']}:{qid}".encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
    return "final" if h < bench["final_share"] else "calibration"


# ------------------------------------------------------------------ capítulos do manual (dentro da imagem)

def chunk_topics(session, bench: dict, base_id: int) -> tuple[dict[int, str | None], dict[int, list[str]]]:
    from sqlalchemy import text
    by_title = {v: k for k, v in bench["topics"].items()}
    rows = session.execute(text("""
        SELECT c.id, c.section, tsvector_to_array(c.tsv) AS lex
          FROM vetorml.knowledge_chunks c
          JOIN vetorml.knowledge_documents d ON d.id = c.document_id AND d.current_version_id = c.document_version_id
         WHERE c.knowledge_base_id = :b AND c.active AND d.deleted_at IS NULL
         ORDER BY c.document_id, c.ordinal"""), {"b": base_id}).all()
    topics: dict[int, str | None] = {}
    lexemes: dict[int, list[str]] = {}
    current: str | None = None
    for r in rows:
        title = (r.section or "").split(" > ")[-1] if " > " in (r.section or "") else None
        if title and title not in SUBSECTIONS:
            if title not in by_title:
                raise SystemExit(f"capítulo desconhecido no manual: {title!r} — atualize 'topics' no benchmark")
            current = by_title[title]
        topics[r.id] = current
        lexemes[r.id] = list(r.lex)
    return topics, lexemes


def _session(application: str, tenant: str):
    from vetorml.db import _session_factory, bind_scope
    s = _session_factory()()
    bind_scope(s, application, tenant)
    return s


def cmd_collect(args: argparse.Namespace) -> None:
    from vetorml.config import get_settings
    from vetorml.knowledge.search import load_provider, search

    bench = load_bench()
    settings = get_settings()
    provider = load_provider(settings)
    out: dict = {"benchmark_version": bench["version"], "base_id": args.base, "questions": []}
    with _session(args.application, args.tenant) as s:
        topics, chunk_lex = chunk_topics(s, bench, args.base)
        out["chunks"] = len(topics)
        out["chunk_lexemes"] = {str(k): v for k, v in chunk_lex.items()}
        out["thresholds"] = {"min_sim": settings.search_min_similarity, "min_sim_lex": settings.search_min_similarity_lexical,
                             "min_cov": settings.search_min_lexical_coverage}
        for q in bench["questions"]:
            res = search(s, settings, provider, [args.base], q["q"], settings.search_candidates, "hybrid", True)
            lex = res.lexemes
            out["questions"].append({"id": q["id"], "lexemes": lex, "hits": [
                {"chunk": h.chunk_id, "topic": topics.get(h.chunk_id), "sim": h.vector_similarity,
                 "matched": [x for x in lex if x in set(chunk_lex.get(h.chunk_id, []))],
                 "vpos": h.vector_position, "tpos": h.text_position, "score": h.score, "kb": h.knowledge_base_id}
                for h in res.hits]})
        s.rollback()
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"{len(out['questions'])} perguntas, {out['chunks']} trechos → {args.out}")


# ------------------------------------------------------------------ regra de evidência e métricas (python puro)

def prefix_match(term: str, chunk_terms: list[str], min_len: int) -> bool:
    """Casa radicais inconsistentes do stemmer (lead/leads, qualif/qualificaca) quando o menor tem min_len+."""
    return any(min(len(term), len(c)) >= min_len and (c.startswith(term) or term.startswith(c)) for c in chunk_terms)


def evidence(hit: dict, lexemes: list[str], rule: dict, generic: set[str], chunk_lex: dict | None = None) -> bool:
    lex = [x for x in lexemes if not (rule["ignore_generic"] and x in generic)]
    if rule.get("prefix_min") and chunk_lex is not None:
        terms = chunk_lex.get(str(hit["chunk"]), [])
        matched = [x for x in lex if x in hit["matched"] or prefix_match(x, terms, rule["prefix_min"])]
    else:
        matched = [x for x in hit["matched"] if x in lex]
    cov = len(matched) / len(lex) if lex else 0.0
    if hit["sim"] >= rule["min_sim"] and cov >= rule["main_min_cov"]:
        return True
    return (hit["sim"] >= rule["min_sim_lex"] and len(lex) >= rule["min_lexemes"]
            and cov >= rule["min_cov"])


def outcome(q: dict, feats: dict, rule: dict, generic: set[str], chunk_lex: dict | None, top_k: int = 3) -> dict:
    hits = sorted(feats["hits"], key=lambda h: (-h["score"], -h["sim"]))
    ev = [h for h in hits if evidence(h, feats["lexemes"], rule, generic, chunk_lex)][:top_k]
    return judge(q, [h["topic"] for h in ev])


def judge(q: dict, topics: list[str | None]) -> dict:
    expect = q.get("expect")
    answered = bool(topics)
    top1_ok = answered and expect is not None and topics[0] in expect
    if expect is None:
        kind, ok = "abstain", not answered
    elif q.get("abstain_ok"):
        kind, ok = "ambiguous", (not answered) or top1_ok
    else:
        kind, ok = "answerable", top1_ok
    rel = (sum(t in (expect or []) for t in topics) / len(topics)) if answered else None
    return {"id": q["id"], "cat": q["cat"], "kind": kind, "answered": answered, "ok": ok, "top1_ok": top1_ok,
            "hit3": answered and expect is not None and any(t in expect for t in topics),
            "incompatible": answered and not top1_ok, "relevance": rel, "topics": topics}


def metrics(rows: list[dict]) -> dict:
    def share(a: int, b: int) -> float | None:
        return round(a / b, 4) if b else None
    ans = [r for r in rows if r["kind"] == "answerable"]
    abst = [r for r in rows if r["kind"] == "abstain"]
    amb = [r for r in rows if r["kind"] == "ambiguous"]
    answered = [r for r in rows if r["answered"]]
    rels = [r["relevance"] for r in ans if r["relevance"] is not None]
    cats: dict[str, dict] = {}
    for c in sorted({r["cat"] for r in rows}):
        rs = [r for r in rows if r["cat"] == c]
        cats[c] = {"n": len(rs), "ok": sum(r["ok"] for r in rs), "answered": sum(r["answered"] for r in rs)}
    return {
        "n": len(rows),
        "answerable": len(ans), "abstain_expected": len(abst), "ambiguous": len(amb),
        "pertinent_rate": share(sum(r["top1_ok"] for r in ans), len(ans)),
        "hit_at_3": share(sum(r["hit3"] for r in ans), len(ans)),
        "coverage": share(sum(r["answered"] for r in ans), len(ans)),
        "retrieval_precision": share(sum(r["top1_ok"] for r in answered if r["kind"] != "abstain"),
                                     sum(1 for r in answered)),
        "evidence_relevance": round(statistics.mean(rels), 4) if rels else None,
        "abstention_correct": share(sum(not r["answered"] for r in abst), len(abst)),
        "ambiguous_ok": share(sum(r["ok"] for r in amb), len(amb)),
        "false_positives": sum(r["answered"] for r in abst) + sum(r["incompatible"] for r in amb),
        "incompatible_evidence": sum(r["incompatible"] for r in rows),
        "by_category": cats,
    }


def evaluate(bench: dict, feats: dict, rule: dict, split: str) -> tuple[dict, list[dict]]:
    by_id = {f["id"]: f for f in feats["questions"]}
    generic = set(bench.get("generic_lexemes", []))
    rows = [outcome(q, by_id[q["id"]], rule, generic, feats.get("chunk_lexemes")) for q in bench["questions"]
            if split == "all" or split_of(bench, q["id"]) == split]
    return metrics(rows), rows


GRID = {
    "min_sim": [0.85, 0.855, 0.86, 0.865, 0.87, 0.875, 0.88],
    "min_sim_lex": [0.81, 0.82, 0.83, 0.84, 0.85],
    "min_cov": [0.34, 0.5, 0.67],
    "min_lexemes": [2],
    "ignore_generic": [False, True],
    "main_min_cov": [0.0, 0.25, 0.34, 0.5],
    "prefix_min": [0, 4, 5],
}


def cmd_simulate(args: argparse.Namespace) -> None:
    bench = load_bench()
    feats = json.loads(Path(args.features).read_text(encoding="utf-8"))
    rule = dict(BASELINE, **json.loads(args.rule)) if args.rule else dict(BASELINE)
    if args.grid:
        best = []
        for combo in itertools.product(*GRID.values()):
            r = dict(zip(GRID.keys(), combo))
            if r["min_sim_lex"] > r["min_sim"]:
                continue
            m, _ = evaluate(bench, feats, r, "calibration")
            if (m["abstention_correct"] or 0) < args.min_abstention:
                continue
            # Critério: mais respostas pertinentes; depois menos evidência incompatível; depois a menor mudança.
            change = sum(abs(r[k] - BASELINE[k]) if isinstance(r[k], float) else (r[k] != BASELINE[k]) * 0.01
                         for k in r)
            best.append(((-m["pertinent_rate"], m["incompatible_evidence"], change), r, m))
        best.sort(key=lambda x: x[0])
        for key, r, m in best[: args.top]:
            print(json.dumps({"rule": r, "pertinent": m["pertinent_rate"], "abst": m["abstention_correct"],
                              "incompat": m["incompatible_evidence"], "cov": m["coverage"]}, ensure_ascii=False))
        if not best:
            print("nenhuma regra atinge a abstenção mínima na calibração")
        return
    m, rows = evaluate(bench, feats, rule, args.split)
    report = {"rule": rule, "split": args.split, "metrics": m}
    if args.errors:
        qs = {q["id"]: q for q in bench["questions"]}
        report["errors"] = [dict(r, q=qs[r["id"]]["q"], expect=qs[r["id"]].get("expect")) for r in rows if not r["ok"]]
    print(json.dumps(report, ensure_ascii=False, indent=1))


def cmd_inproc(args: argparse.Namespace) -> None:
    """Regra efetiva do código (configuração do ambiente), em processo e só com leituras."""
    from vetorml.config import get_settings
    from vetorml.knowledge.search import load_provider, search

    bench = load_bench()
    settings = get_settings()
    provider = load_provider(settings)
    rows = []
    with _session(args.application, args.tenant) as s:
        topics, _ = chunk_topics(s, bench, args.base)
        for q in bench["questions"]:
            res = search(s, settings, provider, [args.base], q["q"], 3, "hybrid", False)
            row = judge(q, [topics.get(h.chunk_id) for h in res.hits])
            row["split"] = split_of(bench, q["id"])
            rows.append(row)
        s.rollback()
    report = {"settings": {k: getattr(settings, k) for k in ("search_min_similarity", "search_min_similarity_lexical",
                                                              "search_min_lexical_coverage", "search_min_main_coverage",
                                                              "search_ignore_generic_lexemes")},
              "final": metrics([r for r in rows if r["split"] == "final"]),
              "calibration": metrics([r for r in rows if r["split"] == "calibration"]), "rows": rows}
    Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("settings",)} | {
        sp: {k: report[sp][k] for k in ("pertinent_rate", "abstention_correct", "false_positives")}
        for sp in ("calibration", "final")}, ensure_ascii=False))


# ------------------------------------------------------------------ avaliação pela API real

def cmd_api(args: argparse.Namespace) -> None:
    import urllib.error
    import urllib.request

    bench = load_bench()
    token = sys.stdin.readline().strip()
    if not token:
        raise SystemExit("token ausente na entrada padrão")
    with _session(args.application, args.tenant) as s:
        topics, _ = chunk_topics(s, bench, args.base)
        s.rollback()

    def call(query: str, tenant: str) -> tuple[int, dict | None, float]:
        req = urllib.request.Request(f"{args.url}/v1/knowledge/search", method="POST",
                                     data=json.dumps({"query": query, "top_k": 3}).encode(),
                                     headers={"Authorization": f"Bearer {token}", "X-Tenant-ID": tenant,
                                              "Content-Type": "application/json"})
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                body = json.load(resp)
                status = resp.status
        except urllib.error.HTTPError as exc:
            body, status = None, exc.code
        return status, body, (time.perf_counter() - t0) * 1000

    rows, lat, server, leaks = [], [], [], 0
    for q in bench["questions"]:
        status, body, ms = call(q["q"], args.tenant)
        if status != 200 or body is None:
            raise SystemExit(f"{q['id']}: HTTP {status}")
        lat.append(ms)
        server.append(body["timings_ms"]["total"])
        leaks += sum(1 for r in body["results"] if r["knowledge_base_id"] != args.base)
        row = judge(q, [topics.get(r["chunk_id"]) for r in body["results"]])
        row["split"] = split_of(bench, q["id"])
        rows.append(row)
        time.sleep(args.pause)

    cross = {t: call("Como configurar o funil?", t)[0] for t in args.foreign_tenants}

    def pct(xs: list[float], p: float) -> float:
        xs = sorted(xs)
        return round(xs[min(len(xs) - 1, int(round(p * (len(xs) - 1))))], 1)

    report = {
        "url": args.url, "tenant": args.tenant, "benchmark_version": bench["version"],
        "final": metrics([r for r in rows if r["split"] == "final"]),
        "calibration": metrics([r for r in rows if r["split"] == "calibration"]),
        "all": metrics(rows),
        "latency_ms": {"client_p50": pct(lat, .5), "client_p95": pct(lat, .95), "server_p50": pct(server, .5),
                       "server_p95": pct(server, .95), "max": round(max(lat), 1)},
        "isolation": {"results_outside_granted_base": leaks, "foreign_tenant_status": cross},
        "rows": rows,
    }
    Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("final", "latency_ms", "isolation")}, ensure_ascii=False, indent=1))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("collect", "api", "inproc"):
        sp = sub.add_parser(name)
        sp.add_argument("--application", default="vetorleads")
        sp.add_argument("--tenant", default="vetorml08-test")
        sp.add_argument("--base", type=int, default=4)
        sp.add_argument("--out", required=True)
    sub.choices["api"].add_argument("--url", default="http://api:8000")
    sub.choices["api"].add_argument("--pause", type=float, default=0.6, help="respeita o limite de 120 buscas/min")
    sub.choices["api"].add_argument("--foreign-tenants", nargs="*", default=["1", "vetorml-10-inexistente"])
    sp = sub.add_parser("simulate")
    sp.add_argument("--features", required=True)
    sp.add_argument("--split", choices=["calibration", "final", "all"], default="calibration")
    sp.add_argument("--rule", help="JSON com os campos da regra a alterar em relação à BASELINE")
    sp.add_argument("--grid", action="store_true")
    sp.add_argument("--min-abstention", type=float, default=0.95)
    sp.add_argument("--top", type=int, default=10)
    sp.add_argument("--errors", action="store_true")
    args = p.parse_args()
    {"collect": cmd_collect, "simulate": cmd_simulate, "api": cmd_api, "inproc": cmd_inproc}[args.cmd](args)


if __name__ == "__main__":
    main()
