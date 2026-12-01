"""Extração de texto preservando seções, títulos e páginas.

O conteúdo é tratado como dado não confiável: nada é interpretado ou executado, scripts/estilos de HTML são
descartados, XML é lido com defusedxml e ZIPs são conferidos antes de abrir.
"""

from __future__ import annotations

import io
import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

from vetorml.knowledge.formats import DocFormat, FormatError, check_zip

MAX_EXTRACTED_CHARS = 2_000_000
MAX_PDF_PAGES = 500
MAX_JSON_DEPTH = 12


@dataclass(slots=True)
class Segment:
    """Bloco de texto contínuo com o contexto de onde veio."""

    text: str
    headings: tuple[str, ...] = ()
    page: int | None = None


@dataclass(slots=True)
class Extracted:
    segments: list[Segment] = field(default_factory=list)
    title: str | None = None

    @property
    def chars(self) -> int:
        return sum(len(s.text) for s in self.segments)


class _Collector:
    def __init__(self) -> None:
        self.out = Extracted()
        self._stack: list[tuple[int, str]] = []
        self._size = 0

    def heading(self, level: int, text: str) -> None:
        text = _clean_inline(text)
        if not text:
            return
        while self._stack and self._stack[-1][0] >= level:
            self._stack.pop()
        self._stack.append((level, text[:200]))
        if self.out.title is None and level == 1:
            self.out.title = text[:300]

    def text(self, text: str, page: int | None = None) -> None:
        text = text.strip()
        if not text:
            return
        self._size += len(text)
        if self._size > MAX_EXTRACTED_CHARS:
            raise FormatError("Documento excede o limite de texto extraído.")
        self.out.segments.append(Segment(text=text, headings=tuple(h for _, h in self._stack), page=page))


def _clean_inline(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


# ---------------------------------------------------------------- texto e markdown

_NUMBERED_HEADING = re.compile(r"^(\d+(?:\.\d+){0,3})[.)]?\s+(\S.{0,100})$")


def _paragraphs(text: str) -> list[str]:
    return [p for p in re.split(r"\n\s*\n", text) if p.strip()]


def extract_txt(text: str) -> Extracted:
    c = _Collector()
    for para in _paragraphs(text):
        lines = para.strip().splitlines()
        first = lines[0].strip()
        m = _NUMBERED_HEADING.match(first)
        if m and not first.endswith((".", ";", ",")):
            c.heading(m.group(1).count(".") + 2, first)
            lines = lines[1:]
        elif len(lines) == 1 and len(first) <= 80 and first.isupper():
            c.heading(1 if c.out.title is None else 2, first.title())
            continue
        c.text("\n".join(lines))
    return c.out


_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_MD_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_MD_EMPH = re.compile(r"(\*\*|__|\*|_|`)(?=\S)(.+?)(?<=\S)\1")


def _md_inline(text: str) -> str:
    text = _MD_LINK.sub(r"\1", text)
    text = _MD_EMPH.sub(r"\2", text)
    return text


def extract_markdown(text: str) -> Extracted:
    c = _Collector()
    _feed_markdown(c, text)
    return c.out


def _feed_markdown(c: _Collector, text: str, offset: int = 0) -> None:
    """Markdown → seções. offset desloca os níveis de título (Markdown aninhado em JSON)."""
    buf: list[str] = []
    fence = False

    def flush() -> None:
        if buf:
            for para in _paragraphs("\n".join(buf)):
                c.text(_md_inline(para))
            buf.clear()

    for line in text.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
            continue
        m = None if fence else _MD_HEADING.match(line)
        if m:
            flush()
            c.heading(len(m.group(1)) + offset, _md_inline(m.group(2)))
        else:
            buf.append(re.sub(r"^\s{0,3}(?:[-*+]|\d+[.)])\s+", "- ", line) if not fence else line)
    flush()


# ---------------------------------------------------------------- HTML

_SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "iframe", "object", "embed", "canvas", "head"}
_BLOCK_TAGS = {"p", "div", "li", "ul", "ol", "table", "tr", "section", "article", "br", "dd", "dt", "blockquote", "pre",
               "header", "footer", "main", "aside", "nav", "form", "dl", "td", "th", "hr"}


class _HtmlExtractor(HTMLParser):
    def __init__(self, collector: _Collector) -> None:
        super().__init__(convert_charrefs=True)
        self.c = collector
        self.skip = 0
        self.heading_level: int | None = None
        self.buf: list[str] = []
        self.doc_title: list[str] = []
        self.in_title = False

    def _flush(self) -> None:
        text = _clean_inline(" ".join(self.buf))
        self.buf.clear()
        if not text:
            return
        if self.heading_level is not None:
            self.c.heading(self.heading_level, text)
        else:
            self.c.text(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self.in_title = True
        if tag in _SKIP_TAGS:
            self.skip += 1
            return
        if self.skip:
            return
        if re.fullmatch(r"h[1-6]", tag):
            self._flush()
            self.heading_level = int(tag[1])
        elif tag in _BLOCK_TAGS:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False
        if tag in _SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if re.fullmatch(r"h[1-6]", tag):
            self._flush()
            self.heading_level = None
        elif tag in _BLOCK_TAGS:
            self._flush()

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.doc_title.append(data)
        elif not self.skip:
            self.buf.append(data)

    def close(self) -> None:
        super().close()
        self._flush()


def extract_html(text: str) -> Extracted:
    c = _Collector()
    parser = _HtmlExtractor(c)
    parser.feed(text)
    parser.close()
    title = _clean_inline(" ".join(parser.doc_title))
    if title:
        c.out.title = title[:300]
    return c.out


# ---------------------------------------------------------------- PDF

def extract_pdf(data: bytes) -> Extracted:
    from pypdf import PdfReader  # import tardio: só o processo de extração carrega o pypdf

    reader = PdfReader(io.BytesIO(data), strict=False)
    if reader.is_encrypted:
        raise FormatError("PDF protegido por senha não é suportado.")
    if len(reader.pages) > MAX_PDF_PAGES:
        raise FormatError(f"PDF com mais de {MAX_PDF_PAGES} páginas.")
    c = _Collector()
    meta_title = (reader.metadata.title if reader.metadata else None) or None
    for number, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        for para in _paragraphs(text) if "\n\n" in text else [text]:
            c.text(para, page=number)
    if not c.out.segments:
        raise FormatError("PDF sem camada de texto (OCR não é suportado).")
    c.out.title = str(meta_title)[:300] if meta_title else None
    return c.out


# ---------------------------------------------------------------- DOCX

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_HEADING_STYLE = re.compile(r"^(?:heading|t[ií]tulo|ttulo)\s*([1-6])$", re.IGNORECASE)


def extract_docx(data: bytes) -> Extracted:
    from defusedxml import ElementTree  # bloqueia entidades externas e expansão de entidades

    zf = check_zip(data)
    root = ElementTree.fromstring(zf.read("word/document.xml"))
    body = root.find(f"{_W}body")
    if body is None:
        raise FormatError("DOCX sem corpo.")
    c = _Collector()
    for block in body:
        if block.tag == f"{_W}p":
            style_el = block.find(f"{_W}pPr/{_W}pStyle")
            style = (style_el.get(f"{_W}val") or "") if style_el is not None else ""
            text = "".join(t.text or "" for t in block.iter(f"{_W}t"))
            if style.lower() == "title":
                c.heading(1, text)
                continue
            m = _HEADING_STYLE.match(style.replace("_", " ").replace("-", " ").strip())
            if m:
                c.heading(int(m.group(1)), text)
            else:
                c.text(text)
        elif block.tag == f"{_W}tbl":
            for row in block.iter(f"{_W}tr"):
                cells = [_clean_inline("".join(t.text or "" for t in cell.iter(f"{_W}t"))) for cell in row.iter(f"{_W}tc")]
                c.text(" | ".join(x for x in cells if x))
    return c.out


# ---------------------------------------------------------------- JSON estruturado

_TITLE_KEYS = ("title", "titulo", "título", "name", "nome", "heading", "section", "secao", "seção")
_BODY_KEYS = ("content", "conteudo", "conteúdo", "text", "texto", "body", "description", "descricao", "descrição")
_LIST_KEYS = ("sections", "secoes", "seções", "items", "itens", "faq", "children", "documents", "entries")


_MD_BODY = re.compile(r"(?m)^#{1,6}\s+\S")


def _first(obj: dict[str, object], keys: tuple[str, ...]) -> object | None:
    lowered = {k.lower(): v for k, v in obj.items()}
    for k in keys:
        if k in lowered:
            return lowered[k]
    return None


def _walk_json(c: _Collector, node: object, level: int, depth: int) -> None:
    if depth > MAX_JSON_DEPTH:
        raise FormatError("JSON aninhado demais.")
    if isinstance(node, list):
        for item in node:
            _walk_json(c, item, level, depth + 1)
        return
    if not isinstance(node, dict):
        if node is not None:
            c.text(str(node))
        return
    lowered = {k.lower(): v for k, v in node.items()}
    question = lowered.get("question") or lowered.get("pergunta")
    answer = lowered.get("answer") or lowered.get("resposta")
    if isinstance(question, str) and answer is not None:
        c.heading(level, question)
        c.text(answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False))
        return
    title = _first(node, _TITLE_KEYS)
    if isinstance(title, str):
        c.heading(level, title)
    body = _first(node, _BODY_KEYS)
    if title is not None and body is None:
        # Ex.: {"nome": "Básico", "preco": 10}: o título vira seção e os demais campos simples viram texto.
        used = {k for k in node if k.lower() in _TITLE_KEYS}
        lines = [f"{k}: {v}" for k, v in node.items() if k not in used and isinstance(v, (str, int, float, bool))]
        if lines:
            c.text("\n".join(lines))
    if isinstance(body, str):
        if _MD_BODY.search(body):
            # Conteúdo em Markdown (ex.: tópicos de manual): os títulos internos viram subseções.
            _feed_markdown(c, body, offset=level)
        else:
            c.text(body)
    elif isinstance(body, list):
        c.text("\n".join(str(x) for x in body if isinstance(x, (str, int, float))))
    children = _first(node, _LIST_KEYS)
    if isinstance(children, (list, dict)):
        _walk_json(c, children, level + 1, depth + 1)
    if title is None and body is None and children is None:
        # Objeto livre: vira linhas "chave: valor" (sem interpretar nada).
        lines = [f"{k}: {v}" for k, v in node.items() if isinstance(v, (str, int, float, bool))]
        if lines:
            c.text("\n".join(lines))
        for k, v in node.items():
            if isinstance(v, (dict, list)):
                c.heading(level, str(k))
                _walk_json(c, v, level + 1, depth + 1)


def extract_json(text: str) -> Extracted:
    data = json.loads(text)
    c = _Collector()
    if isinstance(data, dict):
        title = _first(data, _TITLE_KEYS)
        if isinstance(title, str):
            c.out.title = title[:300]
    _walk_json(c, data, 1, 0)
    return c.out


# ---------------------------------------------------------------- entrada

def extract(fmt: DocFormat, data: bytes) -> Extracted:
    if fmt is DocFormat.PDF:
        out = extract_pdf(data)
    elif fmt is DocFormat.DOCX:
        out = extract_docx(data)
    else:
        text = data.decode("utf-8-sig")
        out = {
            DocFormat.TXT: extract_txt,
            DocFormat.MARKDOWN: extract_markdown,
            DocFormat.HTML: extract_html,
            DocFormat.JSON: extract_json,
        }[fmt](text)
    if not out.segments:
        raise FormatError("Nenhum texto extraído do documento.")
    return out
