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
