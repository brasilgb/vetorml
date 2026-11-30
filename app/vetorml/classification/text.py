"""Normalização de texto para as regras: minúsculas, sem acentos, sem pontuação, abreviações comuns de chat expandidas."""

from __future__ import annotations

import re
import unicodedata

# Abreviações frequentes em WhatsApp/WebChat. Só tokens inteiros; nada específico de uma aplicação.
ABBREVIATIONS: dict[str, str] = {
    "vc": "voce", "vcs": "voces", "q": "que", "pq": "porque", "tb": "tambem", "tbm": "tambem", "obg": "obrigado",
    "obgd": "obrigado", "obgda": "obrigada", "blz": "beleza", "msg": "mensagem", "qto": "quanto", "qnto": "quanto",
    "td": "tudo", "hj": "hoje", "n": "nao", "ñ": "nao", "p": "para", "pra": "para", "pro": "para o", "cel": "celular",
    "orc": "orcamento", "info": "informacao", "infos": "informacoes", "vlw": "valeu", "flw": "falou", "bjs": "beijos",
    "sds": "saudacoes", "dps": "depois", "agr": "agora", "tmb": "tambem", "qdo": "quando",
}

NEGATIONS = frozenset({"nao", "nunca", "jamais", "nem", "sem"})
NEGATION_WINDOW = 3  # tokens antes do termo

_URL = re.compile(r"(https?://\S+|www\.\S+)", re.IGNORECASE)
_NON_WORD = re.compile(r"[^\w\s]+")
_SPACES = re.compile(r"\s+")


def strip_accents(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", value) if not unicodedata.combining(c))


def normalize(value: str) -> str:
    """Texto para regras de palavra-chave. URLs viram o token 'url' (o texto bruto vai para as regex)."""
    text = strip_accents(value.lower())
    text = _URL.sub(" url ", text)
    text = _NON_WORD.sub(" ", text).replace("_", " ")
    tokens = [ABBREVIATIONS.get(t, t) for t in _SPACES.split(text.strip()) if t]
    return " ".join(tokens)


def normalize_raw(value: str) -> str:
    """Texto para regex: minúsculas e sem acentos, preservando pontuação e URLs."""
    return _SPACES.sub(" ", strip_accents(value.lower())).strip()


def tokens(value: str) -> list[str]:
    return value.split() if value else []


def is_negated(normalized: str, start: int) -> bool:
    """True se há negação nos NEGATION_WINDOW tokens imediatamente antes da posição `start` (texto normalizado)."""
    before = normalized[:start].split()[-NEGATION_WINDOW:]
    return any(t in NEGATIONS for t in before)
