"""Normalização e divisão em fragmentos semânticos.

Fragmentos não atravessam seções nem páginas: cada um herda o caminho de títulos e a página de origem, que vão
para a resposta da busca como referência. Seções longas são divididas por parágrafo e, se preciso, por frase, com
uma pequena sobreposição para não cortar o contexto.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from vetorml.knowledge.extract import Segment

MAX_WORDS = 160
OVERLAP_WORDS = 30
MIN_WORDS = 12

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f​-‏  ﻿]")
_SENTENCE = re.compile(r"(?<=[.!?;:])\s+(?=\S)")


@dataclass(frozen=True, slots=True)
class Chunk:
    ordinal: int
    content: str
    section: str | None
    page: int | None
    word_count: int


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text)
    text = _CONTROL.sub("", text).replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)  # hifenização de quebra de linha (PDF)
    lines = [re.sub(r" {2,}", " ", ln).strip() for ln in text.split("\n")]
    out: list[str] = []
    for ln in lines:
        if not ln:
            if out and out[-1] != "":
                out.append("")
            continue
        # Junta linhas quebradas no meio da frase; mantém itens de lista em linhas próprias.
        if out and out[-1] and not ln.startswith(("- ", "• ", "* ")) and not out[-1].endswith((".", ":", "!", "?", ";")):
            out[-1] = f"{out[-1]} {ln}"
        else:
            out.append(ln)
    return "\n".join(out).strip()


def _split_long(text: str) -> list[str]:
    """Divide um bloco em pedaços de até MAX_WORDS, por parágrafo e depois por frase, com sobreposição."""
    units: list[str] = []
    for para in re.split(r"\n{2,}|\n(?=- )", text):
        words = para.split()
        if len(words) <= MAX_WORDS:
            units.append(para.strip())
        else:
            units.extend(s.strip() for s in _SENTENCE.split(para) if s.strip())

    pieces: list[str] = []
    current: list[str] = []
    for unit in units:
        unit_words = unit.split()
        while len(unit_words) > MAX_WORDS:  # frase gigante: corte duro
            if current:
                pieces.append(" ".join(current))
                current = current[-OVERLAP_WORDS:]
            take = MAX_WORDS - len(current)
            current.extend(unit_words[:take])
            unit_words = unit_words[take:]
            pieces.append(" ".join(current))
            current = current[-OVERLAP_WORDS:]
        if len(current) + len(unit_words) > MAX_WORDS and current:
            pieces.append(" ".join(current))
            current = current[-OVERLAP_WORDS:]
        current.extend(unit_words)
    if current and (not pieces or len(current) > OVERLAP_WORDS):
        pieces.append(" ".join(current))
    return pieces


def chunk_segments(segments: list[Segment]) -> list[Chunk]:
    # Agrupa segmentos consecutivos do mesmo contexto (títulos + página).
    groups: list[tuple[tuple[str, ...], int | None, list[str]]] = []
    for seg in segments:
        text = normalize(seg.text)
        if not text:
            continue
        if groups and groups[-1][0] == seg.headings and groups[-1][1] == seg.page:
            groups[-1][2].append(text)
        else:
            groups.append((seg.headings, seg.page, [text]))

    chunks: list[Chunk] = []
    for headings, page, texts in groups:
        section = " > ".join(headings) if headings else None
        block = "\n\n".join(texts)
        for piece in _split_long(block):
            words = len(piece.split())
            # Fragmento minúsculo sem título próprio é anexado ao anterior do mesmo contexto.
            if words < MIN_WORDS and chunks and chunks[-1].section == section and chunks[-1].page == page:
                prev = chunks[-1]
                chunks[-1] = Chunk(prev.ordinal, f"{prev.content}\n{piece}", section, page, prev.word_count + words)
                continue
            chunks.append(Chunk(len(chunks), piece, section, page, words))
    return chunks


def embedding_text(title: str | None, section: str | None, content: str) -> str:
    """Texto enviado ao modelo: contexto (título/seção) + conteúdo."""
    head = " — ".join(x for x in (title, section) if x)
    return f"{head}\n{content}" if head else content
