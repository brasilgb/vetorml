"""Compreensão da consulta sem IA generativa e sem modelos novos (VETORML-13).

Três etapas determinísticas, aplicadas antes da busca híbrida quando `search_query_expansion` está ligado:

1. **Normalização do português informal**: abreviações e grafias de chat ("vc", "pq", "zap", "msg", "p/") viram a
   forma por extenso. O texto normalizado alimenta o embedding e a busca textual.
2. **Correção ortográfica limitada ao vocabulário das bases consultadas**: uma palavra que não existe no conteúdo
   (nem como radical) é trocada pela palavra do conteúdo mais frequente a distância de edição 1 (2 a partir de 7
   letras). Não existe dicionário externo: só se corrige para termos que as próprias bases contêm.
3. **Sinônimos por aplicação**: cada termo útil vira um grupo de alternativas (OR na busca textual). Para a
   cobertura lexical, o grupo conta uma vez: casar "zap" ou "whatsapp" é o mesmo termo coberto.

Os dicionários são vocabulário de produto, não perguntas de teste. Entradas novas devem ser termos que um usuário
real usa para algo que existe no sistema.
"""

from __future__ import annotations

import math
import re
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.orm import Session

TS_CONFIG = "vetorml.pt_unaccent"

# Abreviações e grafias informais (palavra inteira, sem acento, minúscula) → forma por extenso.
INFORMAL: dict[str, str] = {
    "vc": "você", "vcs": "vocês", "voce": "você", "q": "que", "pq": "por que", "porq": "por que", "oq": "o que",
    "tb": "também", "tbm": "também", "msg": "mensagem", "msgs": "mensagens", "zap": "whatsapp",
    "zapzap": "whatsapp", "zapp": "whatsapp", "wpp": "whatsapp", "whats": "whatsapp", "wats": "whatsapp",
    "wts": "whatsapp", "wa": "whatsapp", "email": "e-mail", "emails": "e-mails", "add": "adicionar",
    "adc": "adicionar", "cfg": "configurar", "config": "configurar", "configs": "configurações",
    "info": "informação", "infos": "informações", "qdo": "quando", "qnd": "quando", "hj": "hoje", "td": "tudo",
    "tds": "todos", "mto": "muito", "pra": "para", "qtd": "quantidade", "qtde": "quantidade", "nro": "número", "obs": "observação", "orc": "orçamento", "docs": "documentos", "doc": "documento",
    "app": "aplicativo", "cel": "celular", "fone": "telefone", "tel": "telefone",
    "dps": "depois", "blz": "", "vlw": "", "obg": "", "pfv": "", "pf": "", "plmds": "",
}

# "p/", "c/", "s/" e "OS"/"O.S." (ordem de serviço) precisam de regra própria: "os" minúsculo é artigo.
_SLASH = re.compile(r"(?<!\w)([pcs])/(?=\s|\w)", re.IGNORECASE)
_SLASH_MAP = {"p": "para ", "c": "com ", "s": "sem "}
_OS_UPPER = re.compile(r"(?<!\w)O\.?S\.?(?!\w)")
_OS_VERB = re.compile(
    r"(?i)(?<!\w)(uma|nova|novas|da|na|de|das|nas|minha|minhas|abrir|abro|criar|crio|imprimir|editar|fechar|"
    r"finalizar|cancelar|excluir|lançar|lancar|cadastrar|gerar|enviar|status|numero|número)\s+os(?!\w)")
_WORD = re.compile(r"[0-9a-zà-öø-ÿ]+(?:-[0-9a-zà-öø-ÿ]+)*", re.IGNORECASE)

# Grupos de sinônimos (forma de dicionário). "common" vale para todas as aplicações.
SYNONYMS: dict[str, list[list[str]]] = {
    "common": [
        ["cadastrar", "registrar", "incluir", "adicionar", "inserir", "criar"],
        ["excluir", "apagar", "remover", "deletar"],
        ["editar", "alterar", "modificar", "mudar", "trocar"],
        ["configurar", "configuração", "parametrizar"],
        ["pesquisar", "buscar", "procurar", "localizar", "encontrar"],
        ["visualizar", "consultar", "acompanhar"],
        ["enviar", "mandar", "disparar"],
        ["desativar", "inativar", "bloquear", "suspender"],
        ["restaurar", "recuperar", "desfazer"],
        ["usuário", "colaborador", "funcionário", "membro"],
        ["senha", "password"],
        ["relatório", "report"],
        ["imprimir", "impressão"],
        ["celular", "telefone"],
    ],
    "vetorleads": [
        ["negócio", "oportunidade", "negociação"],
        ["funil", "pipeline", "kanban"],
        ["ganho", "ganhei", "fechado", "fechei", "vendido"],
        ["perdido", "perdi", "perdeu"],
        ["campanha", "disparo"],
        ["proposta", "orçamento", "cotação"],
        ["captar", "capturar", "prospectar", "garimpar", "minerar", "raspar", "extrair"],
        ["extensão", "plugin", "chrome"],
        ["follow-up", "lembrete", "retorno"],
        ["plano", "assinatura", "mensalidade"],
        ["consumo", "créditos", "cota"],
        ["robô", "bot", "automação"],
        ["conversa", "inbox"],
        ["spam", "indesejada", "indesejado"],
        ["lixeira", "lixo", "excluídas", "descartadas"],
        ["qualificar", "pontuar", "score"],
        ["descadastro", "descadastrar", "desinscrever"],
    ],
    "vetoros": [
        ["ordem", "chamado"],
        ["orçamento", "cotação"],
        ["equipamento", "aparelho"],
        ["peça", "componente", "material"],
        ["agenda", "agendamento", "compromisso"],
        ["estoque", "inventário"],
        ["cliente", "consumidor"],
        ["recibo", "comprovante"],
        ["mensalidade", "assinatura", "plano"],
    ],
    "vetorsales": [
        ["pedido", "encomenda"],
        ["vendedor", "representante", "rca"],
        ["catálogo", "vitrine"],
        ["preço", "valor"],
        ["cliente", "comprador", "loja"],
        ["região", "rota", "roteiro"],
        ["sincronizar", "sincronização"],
        ["aplicativo", "apk"],
        ["meta", "objetivo"],
        ["desconto", "abatimento"],
    ],
}


def fold(word: str) -> str:
    """Minúscula e sem acento (mesma ideia do unaccent da configuração textual)."""
    return "".join(ch for ch in unicodedata.normalize("NFKD", word.lower()) if not unicodedata.combining(ch))


def normalize(query: str) -> str:
    """Expande abreviações e grafias informais. Mantém o restante do texto intacto."""
    out = _OS_UPPER.sub("ordem de serviço", query)
    out = _OS_VERB.sub(lambda m: m.group(1) + " ordem de serviço", out)
    out = _SLASH.sub(lambda m: _SLASH_MAP[m.group(1).lower()], out)

    def repl(m: re.Match[str]) -> str:
        word = m.group(0)
        mapped = INFORMAL.get(fold(word))
        return word if mapped is None else mapped

    out = _WORD.sub(repl, out)
    return re.sub(r"\s{2,}", " ", out).strip()


def damerau(a: str, b: str, limit: int) -> int:
    """Distância de Damerau-Levenshtein (transposição adjacente), com corte em `limit` + 1."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev2: list[int] = []
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        best = cur[0]
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
            best = min(best, cur[j])
        if best > limit:
            return limit + 1
        prev2, prev = prev, cur
    return prev[-1]


@dataclass(slots=True)
class Vocabulary:
    words: Counter[str]          # palavras do conteúdo (dobradas), com frequência
    lexemes: frozenset[str]      # radicais presentes nos fragmentos
    df: Counter[str] = field(default_factory=Counter)  # em quantos fragmentos cada radical aparece
    chunks: int = 0
    by_length: dict[int, list[str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for w in self.words:
            self.by_length.setdefault(len(w), []).append(w)

    def idf(self, lexeme: str) -> float:
        """Peso de raridade (IDF suavizado) do termo digitado: raros ("smtp") pesam mais que comuns ("empresa")."""
        return math.log(1 + (self.chunks + 1) / (self.df.get(lexeme, 0) + 1))

    def nearest(self, word: str) -> str | None:
        limit = 1 if len(word) < 7 else 2
        best: tuple[int, int, str] | None = None
        for length in range(len(word) - limit, len(word) + limit + 1):
            for cand in self.by_length.get(length, ()):
                if cand[0] != word[0] and cand[:2] != word[1::-1]:
                    continue  # a 1ª letra raramente está errada; corta o custo da varredura
                d = damerau(word, cand, limit)
                if d <= limit:
                    key = (d, -self.words[cand], cand)
                    if best is None or key < best:
                        best = key
        return best[2] if best else None


_vocab_lock = threading.Lock()
_vocab_cache: dict[tuple[int, ...], tuple[tuple[int, int], float, Vocabulary]] = {}
_lexeme_cache: dict[str, tuple[str, ...]] = {}
VOCAB_TTL_S = 300.0


def _signature(session: Session, base_ids: list[int]) -> tuple[int, int]:
    row = session.execute(text(
        "SELECT count(*), coalesce(max(id), 0) FROM vetorml.knowledge_chunks "
        "WHERE active AND knowledge_base_id = ANY(CAST(:kbs AS bigint[]))"), {"kbs": base_ids}).one()
    return int(row[0]), int(row[1])


def vocabulary(session: Session, base_ids: list[int]) -> Vocabulary:
    """Vocabulário das bases (cache por processo, invalidado quando os fragmentos ativos mudam)."""
    key = tuple(sorted(base_ids))
    sig = _signature(session, base_ids)
    with _vocab_lock:
        hit = _vocab_cache.get(key)
        if hit and hit[0] == sig and time.monotonic() - hit[1] < VOCAB_TTL_S:
            return hit[2]
    words: Counter[str] = Counter()
    lexemes: set[str] = set()
    df: Counter[str] = Counter()
    chunks = 0
    rows = session.execute(text(
        "SELECT coalesce(context, '') || ' ' || content AS body, tsvector_to_array(tsv) AS lex "
        "FROM vetorml.knowledge_chunks WHERE active AND knowledge_base_id = ANY(CAST(:kbs AS bigint[]))"),
        {"kbs": base_ids})
    for body, lex in rows:
        words.update(w for w in (fold(x) for x in _WORD.findall(body)) if len(w) >= 3 and not w.isdigit())
        lexemes.update(lex or ())
        df.update(set(lex or ()))
        chunks += 1
    vocab = Vocabulary(words, frozenset(lexemes), df, chunks)
    with _vocab_lock:
        if len(_vocab_cache) > 64:
            _vocab_cache.clear()
        _vocab_cache[key] = (sig, time.monotonic(), vocab)
    return vocab


def lexemes_of(session: Session, words: Iterable[str]) -> dict[str, tuple[str, ...]]:
    """Radicais de cada palavra pela configuração textual do banco (cache por processo)."""
    words = list(dict.fromkeys(words))
    missing = [w for w in words if w not in _lexeme_cache]
    if missing:
        rows = session.execute(text(
            f"SELECT w, tsvector_to_array(to_tsvector('{TS_CONFIG}', w)) FROM unnest(CAST(:ws AS text[])) AS w"),
            {"ws": missing})
        for w, lex in rows:
            _lexeme_cache[w] = tuple(lex or ())
        if len(_lexeme_cache) > 20000:
            _lexeme_cache.clear()
    return {w: _lexeme_cache.get(w, ()) for w in words}


@dataclass(slots=True)
class Understood:
    text: str                                # consulta normalizada e corrigida (embedding e FTS)
    groups: list[tuple[str, ...]]            # por termo da consulta: radical original + alternativas
    corrections: dict[str, str]              # palavra → correção (sem conteúdo nos logs)
    weights: list[float] = field(default_factory=list)  # IDF de cada grupo no vocabulário das bases

    @property
    def lexemes(self) -> list[str]:
        return [g[0] for g in self.groups]

    @property
    def alternatives(self) -> list[str]:
        return list(dict.fromkeys(x for g in self.groups for x in g))


def understand(session: Session, query: str, base_ids: list[int], applications: Iterable[str],
               typo_correction: bool = True) -> Understood:
    normalized = normalize(query)
    corrections: dict[str, str] = {}
    vocab = vocabulary(session, base_ids) if base_ids else Vocabulary(Counter(), frozenset())
    if typo_correction and base_ids:
        tokens = [m.group(0) for m in _WORD.finditer(normalized)]
        candidates = [fold(t) for t in tokens if len(t) >= 4 and t.isalpha()]
        lex = lexemes_of(session, candidates)
        for word in candidates:
            stems = lex.get(word, ())
            # Sem radical = palavra vazia (stopword); radical existente = palavra válida, mesmo noutra flexão.
            if not stems or word in vocab.words or any(s in vocab.lexemes for s in stems):
                continue
            fixed = vocab.nearest(word)
            if fixed and fixed != word:
                corrections[word] = fixed
        if corrections:
            normalized = _WORD.sub(lambda m: corrections.get(fold(m.group(0)), m.group(0)), normalized)

    # Um grupo por palavra da consulta: "e-mail" gera e-mail/e/mail, mas conta como um termo só.
    tokens = [m.group(0).lower() for m in _WORD.finditer(normalized)]
    per_word = lexemes_of(session, tokens)

    syn_words = [w for app in ("common", *applications) for grp in SYNONYMS.get(app, []) for w in grp]
    syn_lex = lexemes_of(session, syn_words)
    alt: dict[str, set[str]] = {}
    for app in ("common", *applications):
        for grp in SYNONYMS.get(app, []):
            stems = {s for w in grp for s in syn_lex.get(w, ())}
            for s in stems:
                alt.setdefault(s, set()).update(stems)

    groups: list[tuple[str, ...]] = []
    seen: set[str] = set()
    for token in tokens:
        stems = per_word.get(token, ())
        if not stems:
            continue
        head = max(stems, key=len)  # forma composta ("e-mail") representa o grupo
        if head in seen:
            continue
        seen.add(head)
        extra = set(stems) | {a for s in stems for a in alt.get(s, ())}
        groups.append((head, *sorted(extra - {head})))
    weights = [vocab.idf(g[0]) for g in groups]
    return Understood(normalized, groups, corrections, weights)


def applications_of(session: Session, base_ids: list[int]) -> list[str]:
    if not base_ids:
        return []
    return sorted({a for (a,) in session.execute(text(
        "SELECT DISTINCT application_slug FROM vetorml.knowledge_bases "
        "WHERE id = ANY(CAST(:kbs AS bigint[])) AND application_slug IS NOT NULL"), {"kbs": base_ids})})
