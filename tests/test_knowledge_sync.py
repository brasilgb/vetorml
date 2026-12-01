"""VETORML-11: sincronização ordenada a partir da fonte oficial (source_version), listagem e isolamento."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from tests.conftest import auth_h, drain

D = "/v1/knowledge/documents"


def topic(title: str, body: str) -> bytes:
    return json.dumps({"slug": "x", "title": title, "category": "Teste", "content": body}, ensure_ascii=False).encode()


def send(client: TestClient, token: str, base: int, ext: str, data: bytes, version: int | None, tenant: str = "t-100"):  # noqa: ANN201
    form = {"knowledge_base_id": str(base), "external_id": ext, "format": "json", "source": "vetorleads-manual",
            "metadata": json.dumps({"document": "vetorleads-manual", "topic": ext, "language": "pt-BR"})}
    if version is not None:
        form["source_version"] = str(version)
    return client.post(D, headers=auth_h(token, tenant), files={"file": ("t.json", data)}, data=form)


def test_source_version_ordering(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int],
                                 worker: object) -> None:
    kw, base, ext = ktokens["kw"], knowledge["app"], "manual:sync-test:ordem"
    v1 = topic("Ordem de sincronização", "Intro\n\n## Regra\nO lote zeta permanece ativo.")
    r = send(client, kw, base, ext, v1, 10)
    assert r.status_code == 202, r.text
    doc_id = r.json()["document"]["id"]
    drain(worker)
    # idêntico com versão maior: deduplica e só avança a versão de origem
    r = send(client, kw, base, ext, v1, 11)
    assert r.status_code == 200 and r.json()["deduplicated"] and r.json()["document"]["source_version"] == 11
    # evento atrasado (versão menor) com outro conteúdo: recusado, nada muda
    r = send(client, kw, base, ext, topic("Ordem", "conteúdo antigo"), 9)
    assert r.status_code == 409 and r.json()["code"] == "stale_source_version" and r.json()["source_version"] == 11
    # mesma versão, conteúdo diferente: conflito
    assert send(client, kw, base, ext, topic("Ordem", "outro"), 11).status_code == 409
    # nova versão: a anterior continua servindo até a indexação terminar
    v2 = topic("Ordem de sincronização", "Intro\n\n## Regra\nO lote ômega substituiu o lote zeta.")
    r = send(client, kw, base, ext, v2, 12)
    assert r.status_code == 202 and r.json()["document"]["current_version"] == 1
    drain(worker)
    doc = client.get(f"{D}/{doc_id}", headers=auth_h(kw, "t-100")).json()
    assert doc["current_version"] == 2 and doc["source_version"] == 12 and doc["status"] == "ready"
    assert doc["metadata"]["topic"] == ext


def test_delete_respects_source_version(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int],
                                        worker: object) -> None:
    kw, base, ext = ktokens["kw"], knowledge["app"], "manual:sync-test:exclusao"
    r = send(client, kw, base, ext, topic("Exclusão", "Tópico que será removido da busca."), 30)
    doc_id = r.json()["document"]["id"]
    drain(worker)
    r = client.delete(f"{D}/{doc_id}", params={"source_version": 29}, headers=auth_h(kw, "t-100"))
    assert r.status_code == 409
    assert client.get(f"{D}/{doc_id}", headers=auth_h(kw, "t-100")).json()["deleted_at"] is None
    r = client.delete(f"{D}/{doc_id}", params={"source_version": 31}, headers=auth_h(kw, "t-100"))
    assert r.status_code == 200 and r.json()["document"]["status"] == "deleted"
    # upsert atrasado não ressuscita o documento excluído
    assert send(client, kw, base, ext, topic("Exclusão", "Versão antiga reenviada."), 30).status_code == 409
    listed = client.get(D, params={"knowledge_base_id": base, "external_id_prefix": ext},
                        headers=auth_h(kw, "t-100")).json()
    assert listed["items"] == []
    # republicação posterior cria documento novo
    r = send(client, kw, base, ext, topic("Exclusão", "Tópico republicado."), 32)
    assert r.status_code == 202 and r.json()["document"]["id"] != doc_id
    drain(worker)


def test_list_documents_and_isolation(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int]) -> None:
    base = knowledge["app"]
    r = client.get(D, params={"knowledge_base_id": base, "external_id_prefix": "manual:sync-test:", "limit": 1},
                   headers=auth_h(ktokens["kw"], "t-100"))
    assert r.status_code == 200, r.text
    page = r.json()
    assert len(page["items"]) == 1 and page["next_after_id"] is not None
    item = page["items"][0]
    assert len(item["checksum"]) == 64 and item["source_version"] is not None and "content" not in item
    deleted = client.get(D, params={"knowledge_base_id": base, "external_id_prefix": "manual:sync-test:",
                                    "include_deleted": True}, headers=auth_h(ktokens["kw"], "t-100")).json()
    assert any(i["deleted_at"] for i in deleted["items"])
    # outra aplicação não enxerga a base (404, sem revelar existência); leitor sem escrita não envia
    assert client.get(D, params={"knowledge_base_id": base}, headers=auth_h(ktokens["ks"], "t-200")).status_code == 404
    assert send(client, ktokens["kr"], base, "manual:sync-test:leitor", topic("L", "x y z"), 1).status_code == 403
    assert send(client, ktokens["ks"], base, "manual:sync-test:sales", topic("S", "x y z"), 1, "t-200").status_code == 404
    # source_version sem external_id
    r = client.post(D, headers=auth_h(ktokens["kw"], "t-100"), files={"file": ("t.json", topic("A", "b c"))},
                    data={"knowledge_base_id": str(base), "source_version": "1"})
    assert r.status_code == 422


# ---------------------------------------------------------------- VETORML-12: auditoria com PostgreSQL real

def _client(name: str, perms: list[str], tenant: str = "platform") -> str:
    from sqlalchemy.orm import Session

    from tests.conftest import build_engine, migrator_settings
    from vetorml.models import ApiClient, ClientTenantGrant
    from vetorml.security import generate_token, hash_token

    token = generate_token()
    with Session(build_engine(migrator_settings())) as s, s.begin():
        c = ApiClient(name=name, application_slug="vetorleads", token_hash=hash_token(token), permissions=perms)
        c.tenants = [ClientTenantGrant(tenant_id=tenant)]
        s.add(c)
    return token


def test_concurrent_versions_converge_to_newest(client: TestClient, ktokens: dict[str, str],
                                                knowledge: dict[str, int], worker: object) -> None:
    """Envios simultâneos do mesmo documento: a trava de linha serializa, a maior versão vence e não há duplicata."""
    from concurrent.futures import ThreadPoolExecutor

    kw, base, ext = ktokens["kw"], knowledge["app"], "manual:sync-test:concorrencia"
    assert send(client, kw, base, ext, topic("Concorrência", "Versão inicial cem."), 100).status_code == 202
    drain(worker)
    versions = list(range(101, 109))
    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(lambda v: send(client, kw, base, ext, topic("Concorrência", f"Conteúdo da versão {v}."),
                                             v).status_code, versions))
    assert set(codes) <= {202, 409}, codes
    drain(worker)
    page = client.get(D, params={"knowledge_base_id": base, "external_id_prefix": ext},
                      headers=auth_h(kw, "t-100")).json()["items"]
    assert len(page) == 1 and page[0]["source_version"] == 108 and page[0]["status"] == "ready"
    doc = client.get(f"{D}/{page[0]['id']}", headers=auth_h(kw, "t-100")).json()
    assert doc["current_version"] == doc["latest_version"]


def test_concurrent_creation_never_duplicates(client: TestClient, ktokens: dict[str, str],
                                              knowledge: dict[str, int]) -> None:
    from concurrent.futures import ThreadPoolExecutor

    kw, base, ext = ktokens["kw"], knowledge["app"], "manual:sync-test:criacao-simultanea"
    with ThreadPoolExecutor(max_workers=6) as pool:
        codes = list(pool.map(lambda v: send(client, kw, base, ext, topic("Criação", f"Primeira carga {v}."),
                                             v).status_code, range(1, 7)))
    assert codes.count(202) >= 1 and set(codes) <= {202, 409}, codes
    items = client.get(D, params={"knowledge_base_id": base, "external_id_prefix": ext},
                       headers=auth_h(kw, "t-100")).json()["items"]
    assert len(items) == 1


def test_delete_then_recreate_rejects_late_events(client: TestClient, ktokens: dict[str, str],
                                                  knowledge: dict[str, int], worker: object) -> None:
    kw, base, ext = ktokens["kw"], knowledge["app"], "manual:sync-test:recriacao"
    h = auth_h(kw, "t-100")
    first = send(client, kw, base, ext, topic("Recriação", "Conteúdo original do tópico."), 10).json()["document"]["id"]
    drain(worker)
    assert client.delete(f"{D}/{first}", params={"source_version": 20}, headers=h).status_code == 200
    # upsert atrasado depois da exclusão: recusado (não ressuscita o tópico)
    r = send(client, kw, base, ext, topic("Recriação", "Conteúdo atrasado."), 15)
    assert r.status_code == 409 and r.json()["source_version"] == 20
    # republicação com versão nova cria outro documento ativo
    r = send(client, kw, base, ext, topic("Recriação", "Tópico republicado depois da exclusão."), 21)
    assert r.status_code == 202
    second = r.json()["document"]["id"]
    assert second != first
    drain(worker)
    # exclusão atrasada (anterior à republicação) não remove o novo documento
    assert client.delete(f"{D}/{second}", params={"source_version": 20}, headers=h).status_code == 409
    assert client.get(f"{D}/{second}", headers=h).json()["deleted_at"] is None
    # restauração da fonte oficial: versão acima da aplicada volta a ser aceita
    r = send(client, kw, base, ext, topic("Recriação", "Conteúdo após o restore."), 22)
    assert r.status_code == 202


def test_reader_and_sync_credentials_are_separated(client: TestClient, ktokens: dict[str, str],
                                                   knowledge: dict[str, int], worker: object) -> None:
    """Credencial de leitura (só busca) e de sincronização (escreve, não busca) da plataforma do VetorLeads."""
    from sqlalchemy.orm import Session

    from tests.conftest import build_engine, migrator_settings
    from vetorml.models import KnowledgeBase, KnowledgeBaseGrant

    with Session(build_engine(migrator_settings())) as s, s.begin():
        manual = KnowledgeBase(scope="application", application_slug="vetorleads", slug="manual-12",
                               name="Manual 12", created_by="cli")
        s.add(manual)
        s.flush()
        s.add(KnowledgeBaseGrant(knowledge_base_id=manual.id, application_slug="vetorleads", tenant_id="platform"))
        manual_id = manual.id
    reader = _client("vml12-reader", ["knowledge:search"])
    syncer = _client("vml12-sync", ["knowledge:manage", "knowledge:write", "knowledge:read"])

    r = send(client, syncer, manual_id, "manual:vetorleads-manual:zebra", topic("Zebra", "Cadastro de zebras listradas."),
             1, "platform")
    assert r.status_code == 202, r.text
    drain(worker)
    hr, hs = auth_h(reader, "platform"), auth_h(syncer, "platform")

    r = client.post("/v1/knowledge/search", headers=hr, json={"query": "cadastro de zebras listradas",
                                                              "knowledge_base_ids": [manual_id]})
    assert r.status_code == 200 and r.json()["results"][0]["source"]["external_id"] == "manual:vetorleads-manual:zebra"
    # leitor não escreve, não lista, não lê base privada de tenant nem de outra aplicação
    assert send(client, reader, manual_id, "manual:vetorleads-manual:x", topic("X", "y z"), 2, "platform").status_code == 403
    assert client.get(D, params={"knowledge_base_id": manual_id}, headers=hr).status_code == 403
    for other in (knowledge["sales"], knowledge["tenant"]):
        assert client.post("/v1/knowledge/search", headers=hr,
                           json={"query": "senha do cofre", "knowledge_base_ids": [other]}).status_code == 404
    out = client.post("/v1/knowledge/search", headers=hr, json={"query": "senha do cofre da filial"}).json()
    assert all(x["knowledge_base_id"] not in (knowledge["sales"], knowledge["tenant"]) for x in out["results"])
    # outro tenant na mesma credencial: 403
    assert client.post("/v1/knowledge/search", headers=auth_h(reader, "t-100"), json={"query": "zebras"}).status_code == 403
    # sincronização não busca e não escreve em base de outra aplicação ou de tenant
    assert client.post("/v1/knowledge/search", headers=hs, json={"query": "zebras"}).status_code == 403
    assert send(client, syncer, knowledge["sales"], "x:1", topic("S", "a b c"), 1, "platform").status_code == 404
    assert send(client, syncer, knowledge["tenant"], "x:2", topic("T", "a b c"), 1, "platform").status_code == 404
    r = client.post("/v1/knowledge/bases", headers=hs, json={"slug": "intrusa", "name": "Intrusa", "scope": "application"})
    assert r.status_code == 201 and r.json()["application"] == "vetorleads"
