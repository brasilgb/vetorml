"""Qualidade da recuperação em português no corpus fictício (eval/questions.json), pela API real."""

from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from tests.conftest import ROOT, auth_h

MODES = ("hybrid", "vector", "text")


def _match(expect: dict, result: dict, ids: dict[str, int]) -> bool:
    src = result["source"]
    if src["document_id"] != ids[f"doc:{expect['doc']}"]:
        return False
    if "page" in expect:
        return src["page"] == expect["page"]
    return expect["section"].lower() in (src["section"] or "").lower()


def test_retrieval_quality(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int],
                           capsys: object) -> None:
    questions = json.loads((ROOT / "eval" / "questions.json").read_text())["questions"]
    h = auth_h(ktokens["kw"], "t-100")
    report: dict[str, dict] = {}
    for mode in MODES:
        hit1 = hit3 = 0
        rr = 0.0
        false_no_ev = 0
        neg_ok = 0
        lat: list[float] = []
        sims_pos: list[float] = []
        sims_neg: list[float] = []
        misses: list[str] = []
        for item in questions:
            r = client.post("/v1/knowledge/search", headers=h,
                            json={"query": item["q"], "mode": mode, "top_k": 5, "include_below_threshold": True})
            assert r.status_code == 200, r.text
            out = r.json()
            lat.append(out["timings_ms"]["total"])
            evid = [x for x in out["results"] if x["evidence"]]
            top_sim = max((x["vector_similarity"] for x in out["results"]), default=0.0)
            if item["expect"] is None:
                sims_neg.append(top_sim)
                neg_ok += not evid
                continue
            sims_pos.append(top_sim)
            false_no_ev += not evid
            ranks = [i for i, x in enumerate(out["results"]) if _match(item["expect"], x, knowledge)]
            if ranks:
                hit1 += ranks[0] == 0
                hit3 += ranks[0] < 3
                rr += 1 / (ranks[0] + 1)
            if not ranks or ranks[0] > 0:
                misses.append(item["q"])
        n = len(sims_pos)
        report[mode] = {
            "hit@1": round(hit1 / n, 3), "hit@3": round(hit3 / n, 3), "mrr@5": round(rr / n, 3),
            "answerable_marked_no_evidence": false_no_ev, "answerable": n,
            "unanswerable_correctly_no_evidence": neg_ok, "unanswerable": len(sims_neg),
            "latency_ms_p50": round(float(np.percentile(lat, 50)), 1),
            "latency_ms_p95": round(float(np.percentile(lat, 95)), 1),
            "top_similarity_answerable_min": round(min(sims_pos), 3),
            "top_similarity_unanswerable_max": round(max(sims_neg), 3),
            "misses_at_1": misses,
        }
    if os.environ.get("VETORML_EVAL_REPORT"):
        Path(os.environ["VETORML_EVAL_REPORT"]).write_text(json.dumps(report, ensure_ascii=False, indent=1))
    with capsys.disabled():  # type: ignore[attr-defined]
        print("\nEVAL " + json.dumps(report, ensure_ascii=False))

    hy = report["hybrid"]
    assert hy["hit@3"] >= 0.9
    assert hy["hit@1"] >= 0.8
    assert hy["unanswerable_correctly_no_evidence"] >= hy["unanswerable"] - 1
    # Calibração conservadora: prefere declarar ausência de evidência a devolver trecho errado.
    assert hy["answerable_marked_no_evidence"] <= 4
