"""Gera corpus determinístico. Cada família de paráfrases pertence a uma única partição."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VERSION = "ptbr-intents-1"
FRAMES = (
    "{}", "{} por favor", "{} qdo puder", "{} pfv", "{} se possível",
    "{} aqui pelo zap", "{} e agradeço o retorno", "{} assim que der",
    "Mensagem rápida: {}", "Escrevo o seguinte: {}", "{} | consulta de hoje",
    "{} desde já agradeço", "{} estou na rua", "{} podem ver isso?",
    "{} vlw", "{} acabei de chegar",
)


def build():
    rows = []
    source = (ROOT / "synthetic-intents.txt").read_text().splitlines()
    families = []
    for line in source:
        label, train, validation, test = line.split("|")
        families.append((label, train.split(";"), validation.split(";"), test.split(";")))
    for i, (label, *splits) in enumerate(families):
        for split, stems in zip(("train", "validation", "test"), splits, strict=True):
            for j, stem in enumerate(stems):
                group = f"{split}-{i:02d}-{j:02d}"
                secondary_label, *secondary_splits = families[(i + 3) % 13 + 2]
                for k, frame in enumerate(FRAMES if split == "train" else FRAMES[:4]):
                    secondary = []
                    message = frame.format(stem)
                    if label not in {"intencao_desconhecida", "mensagem_irrelevante", secondary_label} and k % 4 == 3:
                        other = secondary_splits[("train", "validation", "test").index(split)]
                        message += " Além disso: " + other[j % len(other)]
                        secondary = [secondary_label]
                    rows.append({
                        "id": f"{group}-{k:02d}", "text": message, "primary": label,
                        "secondary": secondary, "source": "synthetic", "language": "pt-BR",
                        "difficulty": "multi_intent" if secondary else ("informal" if k % 4 else "plain"),
                        "ambiguous": label == "intencao_desconhecida" and "?" not in stem,
                        "out_of_domain": label == "intencao_desconhecida" and "?" in stem,
                        "dataset_version": VERSION, "group": group, "split": split,
                    })
    return rows


if __name__ == "__main__":
    output = ROOT / f"{VERSION}.jsonl"
    with output.open("x", encoding="utf-8") as file:
        for row in build():
            file.write(json.dumps(row, ensure_ascii=False) + "\n")
    test = b"".join(line for line in output.read_bytes().splitlines(keepends=True) if b'"split": "test"' in line)
    (ROOT / f"{VERSION}.test.sha256").write_text(hashlib.sha256(test).hexdigest() + "\n")
