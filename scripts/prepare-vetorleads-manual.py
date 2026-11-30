"""Prepare the published VetorLeads help topics for the existing knowledge upload API."""

import argparse
import hashlib
import json
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manual", type=Path, help="Source docs/manual/vetorleads-manual.json")
    parser.add_argument("output", type=Path, help="New or empty directory for Markdown and upload manifest")
    args = parser.parse_args()

    source = args.manual.read_bytes()
    manual = json.loads(source)
    if manual["schema"] != "vetorleads-manual" or manual["version"] != 1:
        parser.error("unsupported VetorLeads manual schema")
    topics = sorted(
        (topic for topic in manual["topics"] if topic["published"] is True),
        key=lambda topic: (topic["position"], topic["slug"]),
    )
    if not topics:
        parser.error("no published topics")

    filename = "vetorleads-manual.md"
    sections = ["# Manual do VetorLeads", manual["revision"]]
    sections.extend(f"## {topic['title']}\n\n{topic['content'].strip()}" for topic in topics)
    content = ("\n\n".join(sections) + "\n").encode("utf-8")
    manifest = {
        "file": filename,
        "format": "markdown",
        "title": "Manual do VetorLeads",
        "external_id": "vetorleads-manual",
        "source": "vetorleads-manual",
        "source_uri": "gateway/vetorleads/docs/manual/vetorleads-manual.json",
        "sha256": hashlib.sha256(content).hexdigest(),
        "publication_status": "prepared",
        "metadata": {
            "application": "vetorleads",
            "scope": "application",
            "source_revision": manual["revision"],
            "source_sha256": hashlib.sha256(source).hexdigest(),
            "topics": len(topics),
        },
    }
    args.output.mkdir(parents=True, exist_ok=True)
    with (args.output / filename).open("xb") as document:
        document.write(content)
    with (args.output / "manifest.json").open("x", encoding="utf-8") as output:
        json.dump(manifest, output, ensure_ascii=False, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
