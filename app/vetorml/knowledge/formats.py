"""Detecção e validação barata de formato (roda na API, antes de aceitar o upload).

A extração completa roda no worker, em processo separado com limite de memória e tempo.
"""

from __future__ import annotations

import io
import json
import zipfile
from enum import StrEnum


class DocFormat(StrEnum):
    TXT = "txt"
    MARKDOWN = "markdown"
    PDF = "pdf"
    HTML = "html"
    DOCX = "docx"
    JSON = "json"


class FormatError(ValueError):
    """Conteúdo recusado. A mensagem é segura para devolver ao cliente."""


_EXTENSIONS: dict[str, DocFormat] = {
    "txt": DocFormat.TXT,
    "text": DocFormat.TXT,
    "md": DocFormat.MARKDOWN,
    "markdown": DocFormat.MARKDOWN,
    "pdf": DocFormat.PDF,
    "html": DocFormat.HTML,
    "htm": DocFormat.HTML,
    "docx": DocFormat.DOCX,
    "json": DocFormat.JSON,
}

# Limites contra arquivos compactados maliciosos (DOCX é um ZIP).
ZIP_MAX_ENTRIES = 2000
ZIP_MAX_UNCOMPRESSED = 64 * 1024 * 1024
ZIP_MAX_RATIO = 200


def detect_format(filename: str | None, declared: str | None) -> DocFormat:
    if declared:
        try:
            return DocFormat(declared.lower())
        except ValueError as exc:
            raise FormatError(f"Formato não suportado: {declared[:20]}.") from exc
    ext = (filename or "").rsplit(".", 1)[-1].lower() if filename and "." in filename else ""
    if ext in _EXTENSIONS:
        return _EXTENSIONS[ext]
    raise FormatError("Não foi possível identificar o formato; informe 'format'.")


def check_zip(data: bytes) -> zipfile.ZipFile:
    """Abre o ZIP só depois de conferir quantidade de entradas, tamanho total e taxa de compressão."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise FormatError("DOCX inválido (não é um ZIP).") from exc
    infos = zf.infolist()
    if len(infos) > ZIP_MAX_ENTRIES:
        raise FormatError("DOCX com entradas demais.")
    total = sum(i.file_size for i in infos)
    packed = sum(i.compress_size for i in infos) or 1
    if total > ZIP_MAX_UNCOMPRESSED or total / packed > ZIP_MAX_RATIO:
        raise FormatError("DOCX recusado: descompressão excessiva.")
    return zf


def validate(fmt: DocFormat, data: bytes) -> None:
    """Validação estrutural rápida. Não extrai o documento inteiro."""
    if not data:
        raise FormatError("Arquivo vazio.")
    if fmt is DocFormat.PDF:
        if not data[:1024].lstrip().startswith(b"%PDF-"):
            raise FormatError("PDF inválido.")
        return
    if fmt is DocFormat.DOCX:
        zf = check_zip(data)
        if "word/document.xml" not in zf.namelist():
            raise FormatError("DOCX inválido (sem word/document.xml).")
        return
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise FormatError("Texto deve estar em UTF-8.") from exc
    if "\x00" in text:
        raise FormatError("Texto com bytes nulos.")
    if fmt is DocFormat.JSON:
        try:
            json.loads(text)
        except json.JSONDecodeError as exc:
            raise FormatError("JSON inválido.") from exc
