"""Extração, normalização e fragmentação (sem banco)."""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from tests.conftest import CorpusDoc
from vetorml.knowledge.chunking import MAX_WORDS, chunk_segments, normalize
from vetorml.knowledge.extract import Segment, extract
from vetorml.knowledge.formats import DocFormat, FormatError, detect_format, validate
from vetorml.knowledge.pipeline import PermanentError, extract_isolated


def _sections(doc: CorpusDoc) -> list[str | None]:
    out = extract(DocFormat(doc.fmt), doc.data)
    return [c.section for c in chunk_segments(out.segments)]


def test_markdown_preserves_headings(corpus: dict[str, CorpusDoc]) -> None:
    sections = _sections(corpus["vetorleads"])
    assert any(s and s.endswith("Importação por planilha") for s in sections)
    assert all(s and s.startswith("Manual do VetorLeads") for s in sections)


def test_txt_numbered_sections(corpus: dict[str, CorpusDoc]) -> None:
    out = extract(DocFormat.TXT, corpus["vetoros"].data)
    assert out.title and "BACKUP" in out.title.upper()
    sections = {c.section for c in chunk_segments(out.segments)}
    assert any(s and "2. Restauração de dados" in s for s in sections)


def test_html_drops_scripts_and_keeps_sections(corpus: dict[str, CorpusDoc]) -> None:
    out = extract(DocFormat.HTML, corpus["senhas"].data)
    text = " ".join(s.text for s in out.segments)
    assert "alert(" not in text and "font-family" not in text and "texto oculto" not in text
    assert out.title == "Política de senhas e acesso — ABrasilSistemas"
    assert any(s.headings[-1:] == ("Bloqueio de conta",) for s in out.segments)


def test_json_faq(corpus: dict[str, CorpusDoc]) -> None:
    out = extract(DocFormat.JSON, corpus["faturamento"].data)
    assert out.title == "Perguntas frequentes — Faturamento"
    pix = [s for s in out.segments if "Pix" in s.text]
    assert pix and pix[0].headings[-1] == "Quais formas de pagamento são aceitas?"


def test_json_generic_object() -> None:
    data = json.dumps({"produto": "VetorX", "planos": [{"nome": "Básico", "preco": 10}]}).encode()
    out = extract(DocFormat.JSON, data)
    assert "produto: VetorX" in out.segments[0].text
    basico = [s for s in out.segments if s.headings[-1:] == ("Básico",)]
    assert basico and "preco: 10" in basico[0].text


def test_pdf_pages_and_accents(corpus: dict[str, CorpusDoc]) -> None:
    out = extract(DocFormat.PDF, corpus["vetorsales"].data)
    assert {s.page for s in out.segments} == {1, 2}
    text = " ".join(s.text for s in out.segments)
    assert "Sincronização offline" in text and "até 200 metros" in text
    chunks = chunk_segments(out.segments)
    assert {c.page for c in chunks} == {1, 2}


def test_docx_styles(corpus: dict[str, CorpusDoc]) -> None:
    out = extract(DocFormat.DOCX, corpus["vetorchat"].data)
    assert out.title == "Manual de atendimento por WhatsApp no VetorChat"
    assert any(s.headings[-1:] == ("Transferir conversa",) for s in out.segments)


def test_chunks_respect_size_and_overlap() -> None:
    words = [f"palavra{i}" for i in range(500)]
    segs = [Segment(text=". ".join(" ".join(words[i:i + 10]) for i in range(0, 500, 10)), headings=("Longo",))]
    chunks = chunk_segments(segs)
    assert len(chunks) >= 3
    assert all(c.word_count <= MAX_WORDS + 5 for c in chunks)
    # sobreposição: a última palavra de um fragmento reaparece no seguinte
    assert chunks[0].content.split()[-1] in chunks[1].content
    assert all(c.section == "Longo" for c in chunks)


def test_normalize() -> None:
    assert normalize("exem-\nplo de\nlinha quebrada.\n\n\n- item​") == "exemplo de linha quebrada.\n\n- item"


def test_detect_format() -> None:
    assert detect_format("a.MD", None) is DocFormat.MARKDOWN
    assert detect_format("x.bin", "pdf") is DocFormat.PDF
    with pytest.raises(FormatError):
        detect_format("x.exe", None)
    with pytest.raises(FormatError):
        detect_format("x.txt", "exe")


@pytest.mark.parametrize(
    ("fmt", "data"),
    [
        (DocFormat.PDF, b"nao e pdf"),
        (DocFormat.DOCX, b"PK nao e zip"),
        (DocFormat.TXT, b"\xff\xfe\x00latin"),
        (DocFormat.JSON, b"{quebrado"),
        (DocFormat.TXT, b""),
    ],
)
def test_validate_rejects(fmt: DocFormat, data: bytes) -> None:
    with pytest.raises(FormatError):
        validate(fmt, data)


def test_zip_bomb_rejected() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", b"<a>" + b"0" * (70 * 1024 * 1024) + b"</a>")
    with pytest.raises(FormatError, match="descompressão"):
        validate(DocFormat.DOCX, buf.getvalue())


def test_docx_xml_entities_blocked() -> None:
    xml = (b'<?xml version="1.0"?><!DOCTYPE d [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;">]>'
           b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
           b"<w:p><w:r><w:t>&b;</w:t></w:r></w:p></w:body></w:document>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", xml)
    with pytest.raises(PermanentError):
        extract_isolated("docx", buf.getvalue(), timeout_s=30, memory_mb=512)


def test_isolated_extraction_ok_and_pdf_without_text(corpus: dict[str, CorpusDoc]) -> None:
    out = extract_isolated("pdf", corpus["vetorsales"].data, timeout_s=30, memory_mb=512)
    assert out.chars > 100
    from corpus import make_pdf

    with pytest.raises(PermanentError, match="OCR"):
        extract_isolated("pdf", make_pdf([[]], "vazio"), timeout_s=30, memory_mb=512)


def test_json_markdown_body_becomes_sections() -> None:
    """VETORML-11: tópicos de manual trazem Markdown no campo content; os títulos viram subseções."""
    data = json.dumps({"title": "Leads", "content": "Intro.\n\n## Objetivo\nTexto A\n\n## Passos\n1. um\n2. dois"}).encode()
    out = extract(DocFormat.JSON, data)
    assert [s.headings for s in out.segments] == [("Leads",), ("Leads", "Objetivo"), ("Leads", "Passos")]
    assert out.segments[2].text == "- um\n- dois"
