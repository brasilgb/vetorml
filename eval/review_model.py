"""Registra a revisão humana de um candidato offline e verifica seu artefato."""
import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from vetorml.classification.supervised import load_verified


def review(directory: Path, decision: str, reviewer: str, reason: str) -> Path:
    report = json.loads((directory / "manifest.json").read_text())
    artifact = directory / "model.json"
    model = load_verified(artifact, report["artifact_sha256"], None)
    data = json.loads(artifact.read_bytes())
    if (report["status"] != "candidate" or report["version"] != model.version
            or report["algorithm"] != model.algorithm or report["configuration"] != model.policy
            or report["dataset_sha256"] != data["dataset_sha256"]
            or not report.get("selected_test") or not report.get("baseline_test")):
        raise ValueError("manifesto incompatível com o candidato")
    record = directory / "review.json"
    with record.open("x") as destination:
        json.dump({
            "version": model.version, "status": decision, "reviewer": reviewer, "reason": reason,
            "reviewed_at": datetime.now(timezone.utc).isoformat(),
            "artifact_sha256": report["artifact_sha256"],
            "manifest_sha256": hashlib.sha256((directory / "manifest.json").read_bytes()).hexdigest(),
        }, destination, indent=2, ensure_ascii=False)
        destination.write("\n")
    return record


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("decision", choices=("approved", "rejected"))
    parser.add_argument("--reviewer", required=True)
    parser.add_argument("--reason", required=True)
    args = parser.parse_args()
    print(review(args.directory, args.decision, args.reviewer, args.reason))
