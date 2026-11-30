"""Mede o catálogo vigente com mensagens sintéticas reservadas para avaliação."""
import json
import resource
import time
from collections import Counter

import numpy as np

import pytest
from sqlalchemy.orm import Session

from tests.conftest import ROOT, auth_h, build_engine, migrator_settings
from vetorml.models import ApiClient, ClientTenantGrant
from vetorml.security import generate_token, hash_token



def test_intent_holdout(client, decision_token_for_eval, capsys):
    cases = json.loads((ROOT / "eval/intent-holdout.json").read_text())
    matrix = Counter()
    timings = []
    reviews = inconclusive = secondary_found = 0
    headers = auth_h(decision_token_for_eval, "evaluation")
    cpu_start = time.process_time()
    for case in cases:
        started = time.perf_counter()
        response = client.post("/v1/decisions/evaluate", headers=headers,
                               json={"message": case["message"], "channel": "whatsapp"})
        timings.append((time.perf_counter() - started) * 1000)
        assert response.status_code == 200, response.text
        outcome = response.json()
        matrix[case["primary"], outcome["primary_intent"]["slug"]] += 1
        reviews += outcome["needs_review"]
        inconclusive += outcome["strategy"] in {"request_clarification", "no_action"}
        if "secondary" in case:
            secondary_found += case["secondary"] in {item["slug"] for item in outcome["secondary_intents"]}

    labels = sorted({slug for pair in matrix for slug in pair})
    metrics = {}
    for slug in labels:
        tp = matrix[slug, slug]
        actual = sum(matrix[slug, other] for other in labels)
        predicted = sum(matrix[other, slug] for other in labels)
        metrics[slug] = {
            "support": actual,
            "precision": round(tp / predicted, 3) if predicted else None,
            "recall": round(tp / actual, 3) if actual else None,
            "f1": round(2 * tp / (actual + predicted), 3) if actual + predicted else None,
            "false_positive_rate": round((predicted - tp) / (len(cases) - actual), 3),
        }
    report = {
        "cases": len(cases), "correct": sum(matrix[label, label] for label in labels),
        "metrics": metrics,
        "confusion": {expected: {predicted: matrix[expected, predicted] for predicted in labels
                                 if matrix[expected, predicted]} for expected in labels},
        "reviews": reviews, "inconclusive": inconclusive, "secondary_found": secondary_found,
        "latency_ms": {f"p{p}": round(float(np.percentile(timings, p)), 2) for p in (50, 95, 99)},
        "api_process_cpu_seconds": round(time.process_time() - cpu_start, 3),
        "api_process_peak_rss_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
    }
    with capsys.disabled():
        print("\nINTENT_EVAL " + json.dumps(report, ensure_ascii=False))


@pytest.fixture
def decision_token_for_eval(tokens):
    token = generate_token()
    with Session(build_engine(migrator_settings())) as session, session.begin():
        session.add(ApiClient(
            name="intent-holdout", application_slug="vetorleads", token_hash=hash_token(token),
            permissions=["decisions:evaluate", "classification:classify"],
            tenants=[ClientTenantGrant(tenant_id="evaluation")],
        ))
    return token
