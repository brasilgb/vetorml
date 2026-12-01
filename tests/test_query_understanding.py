"""VETORML-13: compreensão da consulta (normalização, correção pelo vocabulário, sinônimos, título) e isolamento
das bases de plataforma das três aplicações."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from tests.conftest import auth_h, build_engine, drain, migrator_settings
from vetorml.config import get_settings
from vetorml.knowledge.query import SYNONYMS, Vocabulary, damerau, fold, normalize

D = "/v1/knowledge/documents"
S = "/v1/knowledge/search"


# ------------------------------------------------------------------ sem banco

def test_normalize_informal_portuguese():
    assert normalize("como conecto o zap?") == "como conecto o whatsapp?"
    assert normalize("vc consegue mandar msg p/ cliente") == "você consegue mandar mensagem para cliente"
    assert normalize("Como abrir uma OS nova") == "Como abrir uma ordem de serviço nova"
    assert normalize("imprimir a O.S. do cliente") == "imprimir a ordem de serviço do cliente"
    assert normalize("criar os pedidos") == "criar ordem de serviço pedidos"  # verbo + "os": ordem de serviço
    assert normalize("todos os pedidos") == "todos os pedidos"            # artigo continua artigo
    assert normalize("blz, como faço?") == ", como faço?"


def test_damerau_and_nearest():
    assert damerau("qualificar", "qaulificar", 2) == 1  # transposição
    assert damerau("funil", "funl", 1) == 1
    assert damerau("abc", "xyz", 1) == 2
    from collections import Counter

    v = Vocabulary(Counter({"qualificar": 5, "qualificacao": 9, "funil": 7, "campanha": 3}), frozenset())
    assert v.nearest("qaulificar") == "qualificar"
    assert v.nearest("campnha") == "campanha"
    assert v.nearest("zzzz") is None


def test_synonym_dictionary_has_no_duplicated_words_per_application():
    for app, groups in SYNONYMS.items():
        words = [fold(w) for g in groups for w in g]
        assert len(words) == len(set(words)), app


def test_default_settings_keep_published_profile():
    s = get_settings()
    assert s.search_query_expansion is False and s.search_title_weight == 0.0


# ------------------------------------------------------------------ com PostgreSQL real

def _app(slug: str) -> None:
    from sqlalchemy.orm import Session

    from vetorml.models import Application

    with Session(build_engine(migrator_settings())) as s, s.begin():
        if s.get(Application, slug) is None:
            s.add(Application(slug=slug, name=slug))


def _client(name: str, app: str, perms: list[str], tenant: str = "platform") -> str:
    from sqlalchemy.orm import Session

    from vetorml.models import ApiClient, ClientTenantGrant
    from vetorml.security import generate_token, hash_token

    token = generate_token()
    with Session(build_engine(migrator_settings())) as s, s.begin():
        c = ApiClient(name=name, application_slug=app, token_hash=hash_token(token), permissions=perms)
        c.tenants = [ClientTenantGrant(tenant_id=tenant)]
        s.add(c)
    return token


def _base(app: str, slug: str) -> int:
    from sqlalchemy.orm import Session

    from vetorml.models import KnowledgeBase, KnowledgeBaseGrant

    with Session(build_engine(migrator_settings())) as s, s.begin():
        b = KnowledgeBase(scope="application", application_slug=app, slug=slug, name=slug, created_by="cli")
        s.add(b)
        s.flush()
        s.add(KnowledgeBaseGrant(knowledge_base_id=b.id, application_slug=app, tenant_id="platform"))
        return b.id


def _topic(app: str, slug: str, title: str, body: str, keywords: list[str]) -> tuple[bytes, str]:
    payload = {"schema": "vetor-knowledge-topic/1", "application": app, "document": f"{app}-manual", "topic": slug,
               "title": title, "keywords": keywords, "content": body}
    meta = {"application": app, "document": f"{app}-manual", "topic": slug, "keywords": keywords}
    return json.dumps(payload, ensure_ascii=False).encode(), json.dumps(meta, ensure_ascii=False)


def _send(client: TestClient, token: str, base: int, app: str, slug: str, title: str, body: str,
          keywords: list[str], version: int):  # noqa: ANN202
    data, meta = _topic(app, slug, title, body, keywords)
    return client.post(D, headers=auth_h(token, "platform"), files={"file": (f"{slug}.json", data)},
                       data={"knowledge_base_id": str(base), "external_id": f"manual:{app}-manual:{slug}",
                             "source_version": str(version), "format": "json", "title": title,
                             "source": f"{app}-manual", "metadata": meta})


@pytest.fixture(scope="module")
def platforms(client: TestClient, worker: object, knowledge: dict[str, int]) -> dict[str, dict[str, object]]:
    """Bases vetorleads/platform, vetoros/platform e vetorsales/platform, cada uma com credenciais próprias."""
    out: dict[str, dict[str, object]] = {}
    docs = {
        "vetorleads": [("whatsapp-empresa", "WhatsApp da empresa", "Conecte o número oficial lendo o QR Code.\n\n"
                        "## Passo a passo\n- Abra Integrações e leia o QR Code do WhatsApp com o celular.", ["whatsapp"]),
                       ("qualificacao", "Qualificação e pontuação comercial", "A qualificação calcula a pontuação "
                        "do prospect.\n\n## Passo a passo\n- Abra o prospect e clique em Qualificar.", ["qualificar"])],
        "vetoros": [("abrir-ordem", "Abertura da ordem de serviço", "Registre a entrada do equipamento do cliente."
                     "\n\n## Passo a passo\n- Clique em Nova ordem de serviço e informe o defeito.", ["ordem"])],
        "vetorsales": [("pedido-web", "Pedido pelo painel web", "Lance o pedido do cliente pelo painel.\n\n"
                        "## Passo a passo\n- Abra Pedidos e clique em Novo pedido.", ["pedido"])],
    }
    for app, topics in docs.items():
        _app(app)
        base = _base(app, f"{app}-manual-13")
        writer = _client(f"{app}-sync-13", app, ["knowledge:manage", "knowledge:write", "knowledge:read"])
        reader = _client(f"{app}-read-13", app, ["knowledge:search"])
        for i, (slug, title, body, kw) in enumerate(topics, start=1):
            r = _send(client, writer, base, app, slug, title, body, kw, i)
            assert r.status_code == 202, r.text
        out[app] = {"base": base, "writer": writer, "reader": reader}
    drain(worker)
    return out


def _search(client: TestClient, token: str, base: int, query: str) -> dict:
    r = client.post(S, headers=auth_h(token, "platform"), json={"query": query, "knowledge_base_ids": [base],
                                                                 "include_below_threshold": True})
    assert r.status_code == 200, r.text
    return r.json()


def test_platform_bases_are_isolated_between_applications(client: TestClient,
                                                          platforms: dict[str, dict[str, object]]) -> None:
    apps = list(platforms)
    for app in apps:
        own = platforms[app]
        assert _search(client, own["reader"], own["base"], "pedido")["knowledge_base_ids"] == [own["base"]]
        for other in apps:
            if other == app:
                continue
            ob = platforms[other]["base"]
            # leitura e escrita em base de outra aplicação: 404, como se não existisse
            r = client.post(S, headers=auth_h(own["reader"], "platform"), json={"query": "pedido ordem", "knowledge_base_ids": [ob]})
            assert r.status_code == 404
            assert _send(client, own["writer"], ob, app, "intrusa", "Intrusa", "texto intruso aqui",
                         [], 99).status_code == 404
            assert client.get(D, params={"knowledge_base_id": ob},
                              headers=auth_h(own["writer"], "platform")).status_code == 404
        # sem lista de bases: nada das bases de plataforma das outras aplicações
        out = client.post(S, headers=auth_h(own["reader"], "platform"), json={"query": "pedido ordem whatsapp"}).json()
        others = {platforms[o]["base"] for o in apps if o != app}
        assert not {x["knowledge_base_id"] for x in out["results"]} & others


def test_revoked_credential_and_grant_stop_access(client: TestClient, platforms: dict[str, dict[str, object]]) -> None:
    from sqlalchemy import update
    from sqlalchemy.orm import Session

    from vetorml.models import ApiClient, KnowledgeBaseGrant

    os_ = platforms["vetoros"]
    reader = _client("vetoros-read-revoke", "vetoros", ["knowledge:search"])
    assert _search(client, reader, os_["base"], "ordem de serviço")["results"]
    with Session(build_engine(migrator_settings())) as s, s.begin():
        s.execute(update(ApiClient).where(ApiClient.name == "vetoros-read-revoke").values(active=False))
    r = client.post(S, headers=auth_h(reader, "platform"), json={"query": "ordem"})
    assert r.status_code == 401
    # revogar a concessão da base tira a base da busca da aplicação (404 ao pedi-la explicitamente)
    with Session(build_engine(migrator_settings())) as s, s.begin():
        s.query(KnowledgeBaseGrant).filter_by(knowledge_base_id=os_["base"]).delete()
    r = client.post(S, headers=auth_h(os_["reader"], "platform"), json={"query": "ordem", "knowledge_base_ids": [os_["base"]]})
    assert r.status_code == 404
    with Session(build_engine(migrator_settings())) as s, s.begin():
        s.add(KnowledgeBaseGrant(knowledge_base_id=os_["base"], application_slug="vetoros", tenant_id="platform"))


def test_query_expansion_handles_informal_typos_and_synonyms(client: TestClient, monkeypatch: pytest.MonkeyPatch,
                                                             platforms: dict[str, dict[str, object]]) -> None:
    leads = platforms["vetorleads"]
    settings = get_settings()
    off = _search(client, leads["reader"], leads["base"], "como conecto o zap")
    monkeypatch.setattr(settings, "search_query_expansion", True)
    monkeypatch.setattr(settings, "search_title_weight", 0.02)
    on = _search(client, leads["reader"], leads["base"], "como conecto o zap")
    top = on["results"][0]
    assert top["source"]["external_id"].endswith(":whatsapp-empresa") and top["lexical_coverage"] > 0
    assert off["results"][0]["lexical_coverage"] < top["lexical_coverage"]
    # erro de digitação corrigido para um termo que existe na base
    typo = _search(client, leads["reader"], leads["base"], "como qaulificar o prospect")
    assert typo["results"][0]["source"]["external_id"].endswith(":qualificacao")
    assert typo["results"][0]["lexical_coverage"] > 0
    # vocabulário da aplicação: "OS" no VetorOS
    os_ = platforms["vetoros"]
    r = _search(client, os_["reader"], os_["base"], "como abro uma OS?")
    assert r["results"][0]["source"]["external_id"].endswith(":abrir-ordem") and r["results"][0]["lexical_coverage"] >= 0.5
    # a pergunta não é gravada: só o hash
    from sqlalchemy import text as sql

    with build_engine(migrator_settings()).connect() as conn:
        assert conn.execute(sql("SELECT count(*) FROM vetorml.knowledge_search_logs "
                                "WHERE query_sha256 IS NULL OR length(query_sha256) <> 64")).scalar() == 0


def test_keywords_metadata_updates_without_reprocessing(client: TestClient, worker: object,
                                                        platforms: dict[str, dict[str, object]]) -> None:
    sales = platforms["vetorsales"]
    body = "Lance o pedido do cliente pelo painel.\n\n## Passo a passo\n- Abra Pedidos e clique em Novo pedido."
    r = _send(client, sales["writer"], sales["base"], "vetorsales", "pedido-web", "Pedido pelo painel web", body,
              ["pedido", "encomenda"], 2)
    # o JSON mudou (palavras-chave fazem parte dele), então é versão nova; os metadados acompanham
    assert r.status_code in (200, 202), r.text
    drain(worker)
    doc = client.get(f"{D}/{r.json()['document']['id']}", headers=auth_h(sales["writer"], "platform")).json()
    assert doc["metadata"]["keywords"] == ["pedido", "encomenda"]


def test_knowledge_stats_per_application(client: TestClient, platforms: dict[str, dict[str, object]],
                                         monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from sqlalchemy.orm import Session

    from vetorml import cli

    engine = build_engine(migrator_settings())
    monkeypatch.setattr(cli, "_session", lambda: Session(engine))
    sales = platforms["vetorsales"]
    _search(client, sales["reader"], sales["base"], "como lançar um pedido pelo painel")
    capsys.readouterr()
    cli.main(["knowledge-stats", "--application", "vetorsales", "--json"])
    out = json.loads(capsys.readouterr().out)
    row = out["applications"]["vetorsales"]
    assert row["topics_active"] >= 1 and row["searches"] >= 1 and row["answered"] + row["abstained"] == row["searches"]
    assert row["latency_p95"] is not None and row["max_source_version"] >= 1
    # sem conteúdo nem perguntas na saída
    assert "pedido" not in json.dumps(row, ensure_ascii=False)
    cli.main(["knowledge-stats"])
    table = capsys.readouterr().out.splitlines()
    assert table[0].startswith("aplicação\t") and any(line.startswith("vetoros\t") for line in table)
