"""Integração da base de conhecimento com PostgreSQL + pgvector reais, worker real e modelo real."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.conftest import auth_h, build_engine, drain, migrator_settings, scalar

S = "/v1/knowledge/search"


def search(client: TestClient, token: str, tenant: str, query: str, **kw: object) -> dict:
    r = client.post(S, json={"query": query, **kw}, headers=auth_h(token, tenant))
    assert r.status_code == 200, r.text
    return r.json()


def mig_scalar(sql: str, **params: object) -> object:
    with Session(build_engine(migrator_settings())) as s:
        return s.execute(text(sql), params).scalar()


# ---------------------------------------------------------------- ingestão

def test_all_formats_indexed(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int]) -> None:
    for key in ("vetorleads", "vetoros", "vetorsales", "vetorchat", "clinica"):
        r = client.get(f"/v1/knowledge/documents/{knowledge['doc:' + key]}", headers=auth_h(ktokens["kw"], "t-100"))
        assert r.status_code == 200, r.text
        doc = r.json()
        assert doc["status"] == "ready", doc
        assert doc["current_version"] == 1 and doc["versions"][0]["chunk_count"] > 0
        assert len(doc["checksum"]) == 64
    pdf = client.get(f"/v1/knowledge/documents/{knowledge['doc:vetorsales']}", headers=auth_h(ktokens["kw"], "t-100"))
    assert pdf.json()["versions"][0]["format"] == "pdf"
    for key in ("senhas", "faturamento"):  # global, enviados pela CLI
        assert mig_scalar("SELECT status FROM vetorml.knowledge_documents WHERE id = :i", i=knowledge[f"doc:{key}"]) == "ready"
    assert mig_scalar("SELECT count(DISTINCT vector_dims(embedding)) FROM vetorml.knowledge_chunks") == 1
    assert mig_scalar("SELECT min(vector_dims(embedding)) FROM vetorml.knowledge_chunks") == 384


def test_pages_and_sections_returned(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int]) -> None:
    out = search(client, ktokens["kw"], "t-100", "A que distância do cliente o vendedor precisa estar para fazer check-in?")
    top = out["results"][0]
    assert top["source"]["document_id"] == knowledge["doc:vetorsales"] and top["source"]["page"] == 2
    out = search(client, ktokens["kw"], "t-100", "Por quanto tempo a conta fica bloqueada após errar a senha?")
    assert out["results"][0]["source"]["section"].endswith("Bloqueio de conta")
    assert out["results"][0]["knowledge_base_scope"] == "global"
    # sem título no envio, vale o título extraído do documento (não o nome do arquivo)
    assert out["results"][0]["source"]["title"] == "Política de senhas e acesso — ABrasilSistemas"


def test_job_status_endpoint(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int]) -> None:
    job_id = mig_scalar("SELECT max(id) FROM vetorml.knowledge_ingestion_jobs WHERE document_id = :d",
                        d=knowledge["doc:clinica"])
    r = client.get(f"/v1/knowledge/jobs/{job_id}", headers=auth_h(ktokens["kw"], "t-100"))
    assert r.status_code == 200 and r.json()["status"] == "succeeded"
    assert r.json()["result"]["versions"][0]["chunks"] >= 1
    # outro tenant não vê o trabalho
    assert client.get(f"/v1/knowledge/jobs/{job_id}", headers=auth_h(ktokens["kw"], "t-101")).status_code == 404


def test_deduplication(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int], corpus: dict) -> None:
    d = corpus["vetorleads"]
    h = auth_h(ktokens["kw"], "t-100")
    # mesmo external_id + mesmo conteúdo
    r = client.post("/v1/knowledge/documents", headers=h, files={"file": (d.filename, d.data)},
                    data={"knowledge_base_id": str(knowledge["app"]), "external_id": "vetorleads"})
    assert r.status_code == 200 and r.json()["deduplicated"] is True and r.json()["job"] is None
    # sem external_id, mesmo conteúdo: também deduplica
    r = client.post("/v1/knowledge/documents", headers=h, files={"file": ("outro-nome.md", d.data)},
                    data={"knowledge_base_id": str(knowledge["app"])})
    assert r.status_code == 200 and r.json()["document"]["id"] == knowledge["doc:vetorleads"]
    assert mig_scalar("SELECT count(*) FROM vetorml.knowledge_document_versions WHERE document_id = :d",
                      d=knowledge["doc:vetorleads"]) == 1


def test_versioning_replaces_chunks(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int],
                                    worker: object) -> None:
    h = auth_h(ktokens["kw"], "t-100")
    v1 = b"# Guia de teste\n\n## Prazo\n\nO prazo de entrega do relatorio trimestral e de 10 dias corridos."
    v2 = b"# Guia de teste\n\n## Prazo\n\nO prazo de entrega do relatorio trimestral passou a ser de 25 dias uteis."
    r = client.post("/v1/knowledge/documents", headers=h, files={"file": ("guia.md", v1)},
                    data={"knowledge_base_id": str(knowledge["tenant"]), "external_id": "guia-prazos"})
    doc_id = r.json()["document"]["id"]
    drain(worker)
    r = client.post("/v1/knowledge/documents", headers=h, files={"file": ("guia.md", v2)},
                    data={"knowledge_base_id": str(knowledge["tenant"]), "external_id": "guia-prazos",
                          "title": "Guia de prazos"})
    assert r.status_code == 202 and r.json()["document"]["latest_version"] == 2
    # Enquanto a v2 não é processada, a busca continua servindo a v1 (sem estado parcial).
    out = search(client, ktokens["kw"], "t-100", "prazo de entrega do relatório trimestral")
    assert any("10 dias" in x["content"] for x in out["results"])
    drain(worker)
    out = search(client, ktokens["kw"], "t-100", "prazo de entrega do relatório trimestral")
    contents = " ".join(x["content"] for x in out["results"])
    assert "25 dias" in contents and "10 dias" not in contents
    assert out["results"][0]["source"]["version"] == 2
    doc = client.get(f"/v1/knowledge/documents/{doc_id}", headers=h).json()
    assert [v["status"] for v in doc["versions"]] == ["ready", "superseded"] and doc["title"] == "Guia de prazos"
    assert mig_scalar("SELECT count(*) FROM vetorml.knowledge_chunks WHERE document_id = :d "
                      "AND document_version_id <> (SELECT current_version_id FROM vetorml.knowledge_documents "
                      "WHERE id = :d)", d=doc_id) == 0


def test_reindex_is_idempotent(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int],
                               worker: object) -> None:
    h = auth_h(ktokens["kw"], "t-100")
    doc_id = knowledge["doc:vetoros"]
    before = mig_scalar("SELECT count(*) FROM vetorml.knowledge_chunks WHERE document_id = :d", d=doc_id)
    j1 = client.post(f"/v1/knowledge/documents/{doc_id}/reindex", headers=h)
    j2 = client.post(f"/v1/knowledge/documents/{doc_id}/reindex", headers=h)
    assert j1.status_code == 202 and j1.json()["id"] == j2.json()["id"]  # um único trabalho pendente
    drain(worker)
    assert client.get(f"/v1/knowledge/jobs/{j1.json()['id']}", headers=h).json()["status"] == "succeeded"
    assert mig_scalar("SELECT count(*) FROM vetorml.knowledge_chunks WHERE document_id = :d", d=doc_id) == before
    # sem permissão de escrita: 403
    r = client.post(f"/v1/knowledge/documents/{doc_id}/reindex", headers=auth_h(ktokens["kr"], "t-100"))
    assert r.status_code == 403


def test_logical_delete_and_controlled_purge(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int],
                                             worker: object) -> None:
    h = auth_h(ktokens["kw"], "t-100")
    r = client.post("/v1/knowledge/documents", headers=h,
                    files={"file": ("temp.txt", "Procedimento temporário: o código do armário azul é girafa.".encode())},
                    data={"knowledge_base_id": str(knowledge["tenant"])})
    doc_id = r.json()["document"]["id"]
    drain(worker)
    assert any(x["source"]["document_id"] == doc_id
               for x in search(client, ktokens["kw"], "t-100", "código do armário azul")["results"])
    r = client.delete(f"/v1/knowledge/documents/{doc_id}", headers=h)
    assert r.status_code == 200 and r.json()["document"]["status"] == "deleted"
    # some da busca imediatamente, antes do worker apagar os fragmentos
    assert mig_scalar("SELECT count(*) FROM vetorml.knowledge_chunks WHERE document_id = :d", d=doc_id) > 0
    assert all(x["source"]["document_id"] != doc_id
               for x in search(client, ktokens["kw"], "t-100", "código do armário azul",
                               include_below_threshold=True)["results"])
    drain(worker)
    assert mig_scalar("SELECT count(*) FROM vetorml.knowledge_chunks WHERE document_id = :d", d=doc_id) == 0
    # o registro e o conteúdo original ficam (auditoria); a API não pode apagar fisicamente
    assert mig_scalar("SELECT count(*) FROM vetorml.knowledge_document_versions WHERE document_id = :d", d=doc_id) == 1
    assert client.delete(f"/v1/knowledge/documents/{doc_id}", headers=h).json()["job"] is None  # idempotente


def test_job_recovered_after_restart(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int],
                                     worker: object) -> None:
    """Simula queda do worker no meio do trabalho: o lease vence e outro worker reprocessa."""
    h = auth_h(ktokens["kw"], "t-100")
    r = client.post("/v1/knowledge/documents", headers=h,
                    files={"file": ("queda.txt", "Documento de teste de recuperação após reinício do container.".encode())},
                    data={"knowledge_base_id": str(knowledge["tenant"])})
    job_id = r.json()["job"]["id"]
    claimed = worker.claim()  # type: ignore[attr-defined]
    assert claimed == job_id
    with Session(build_engine(migrator_settings())) as s, s.begin():  # "container morreu": lease expira
        s.execute(text("UPDATE vetorml.knowledge_ingestion_jobs SET locked_until = now() - interval '1 second' "
                       "WHERE id = :j"), {"j": job_id})
    drain(worker)
    job = client.get(f"/v1/knowledge/jobs/{job_id}", headers=h).json()
    assert job["status"] == "succeeded" and job["attempts"] == 2


def test_transient_failure_retries_with_backoff(client: TestClient, ktokens: dict[str, str],
                                                knowledge: dict[str, int], worker: object,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    h = auth_h(ktokens["kw"], "t-100")
    r = client.post("/v1/knowledge/documents", headers=h,
                    files={"file": ("falha.txt", "Documento para simular falha temporária do motor.".encode())},
                    data={"knowledge_base_id": str(knowledge["tenant"])})
    job_id, doc_id = r.json()["job"]["id"], r.json()["document"]["id"]

    def boom(_texts: list[str]) -> None:
        raise ConnectionError("simulada")

    monkeypatch.setattr(worker.provider, "embed_passages", boom)  # type: ignore[attr-defined]
    drain(worker)
    job = client.get(f"/v1/knowledge/jobs/{job_id}", headers=h).json()
    assert job["status"] == "queued" and job["attempts"] == 1 and job["last_error"] == "ConnectionError"
    monkeypatch.undo()
    with Session(build_engine(migrator_settings())) as s, s.begin():
        s.execute(text("UPDATE vetorml.knowledge_ingestion_jobs SET run_after = now() WHERE id = :j"), {"j": job_id})
    drain(worker)
    assert client.get(f"/v1/knowledge/jobs/{job_id}", headers=h).json()["status"] == "succeeded"
    assert client.get(f"/v1/knowledge/documents/{doc_id}", headers=h).json()["status"] == "ready"


def test_invalid_document_fails_without_retry(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int],
                                              worker: object) -> None:
    from corpus import make_pdf

    h = auth_h(ktokens["kw"], "t-100")
    r = client.post("/v1/knowledge/documents", headers=h, files={"file": ("scan.pdf", make_pdf([[]], "scan"))},
                    data={"knowledge_base_id": str(knowledge["tenant"])})
    assert r.status_code == 202
    job_id, doc_id = r.json()["job"]["id"], r.json()["document"]["id"]
    drain(worker)
    job = client.get(f"/v1/knowledge/jobs/{job_id}", headers=h).json()
    assert job["status"] == "failed" and job["attempts"] == 1 and "OCR" in job["last_error"]
    doc = client.get(f"/v1/knowledge/documents/{doc_id}", headers=h).json()
    assert doc["status"] == "failed" and "OCR" in doc["versions"][0]["error"]


@pytest.mark.parametrize(
    ("filename", "data", "status"),
    [
        ("a.exe", b"MZ", 422),
        ("a.pdf", b"isto nao e pdf", 422),
        ("a.json", b"{x", 422),
        ("a.txt", b"", 422),
    ],
)
def test_upload_validation(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int],
                           filename: str, data: bytes, status: int) -> None:
    r = client.post("/v1/knowledge/documents", headers=auth_h(ktokens["kw"], "t-100"), files={"file": (filename, data)},
                    data={"knowledge_base_id": str(knowledge["tenant"])})
    assert r.status_code == status, r.text


def test_upload_size_limits(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int]) -> None:
    big = b"a" * (10 * 1024 * 1024 + 300 * 1024)
    r = client.post("/v1/knowledge/documents", headers=auth_h(ktokens["kw"], "t-100"), files={"file": ("big.txt", big)},
                    data={"knowledge_base_id": str(knowledge["tenant"])})
    assert r.status_code == 413
    just_over = b"a" * (10 * 1024 * 1024 + 1)  # passa no Content-Length (folga do multipart), barra na leitura
    r = client.post("/v1/knowledge/documents", headers=auth_h(ktokens["kw"], "t-100"),
                    files={"file": ("big.txt", just_over)}, data={"knowledge_base_id": str(knowledge["tenant"])})
    assert r.status_code == 413
    r = client.post(S, headers={**auth_h(ktokens["kw"], "t-100"), "Content-Type": "application/json"},
                    content=b'{"query": "' + b"a" * 70000 + b'"}')
    assert r.status_code == 413


# ---------------------------------------------------------------- isolamento e permissões

def test_tenant_private_isolation(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int]) -> None:
    q = "Qual o horário de funcionamento da clínica aos sábados?"
    own = search(client, ktokens["kw"], "t-100", q)
    assert own["results"] and own["results"][0]["source"]["document_id"] == knowledge["doc:clinica"]
    # mesmo cliente, outro tenant concedido: não vê a base privada do t-100
    other = search(client, ktokens["kw"], "t-101", q, include_below_threshold=True)
    assert knowledge["tenant"] not in other["knowledge_base_ids"]
    assert all(x["source"]["document_id"] != knowledge["doc:clinica"] for x in other["results"])
    # outra aplicação não vê nada de vetorleads, e vetorleads não vê o segredo de vetorsales
    sales = search(client, ktokens["ks"], "t-200", q, include_below_threshold=True)
    assert sales["knowledge_base_ids"] == [knowledge["sales"]]
    leak = search(client, ktokens["kw"], "t-100", "senha do cofre da filial reunião secreta", include_below_threshold=True)
    assert all(x["source"]["document_id"] != knowledge["doc:segredo"] for x in leak["results"])
    # pedir explicitamente a base alheia: 404 (não revela existência)
    r = client.post(S, json={"query": "cofre", "knowledge_base_ids": [knowledge["sales"]]},
                    headers=auth_h(ktokens["kw"], "t-100"))
    assert r.status_code == 404
    for path in (f"/v1/knowledge/documents/{knowledge['doc:segredo']}",):
        assert client.get(path, headers=auth_h(ktokens["kw"], "t-100")).status_code == 404
        assert client.delete(path, headers=auth_h(ktokens["kw"], "t-100")).status_code == 404


def test_global_and_application_require_explicit_grant(client: TestClient, ktokens: dict[str, str],
                                                        knowledge: dict[str, int]) -> None:
    bases = client.get("/v1/knowledge/bases", headers=auth_h(ktokens["kw"], "t-100")).json()
    by_id = {b["id"]: b for b in bases}
    assert by_id[knowledge["global"]]["readable"] and not by_id[knowledge["global"]]["writable"]
    assert by_id[knowledge["app"]]["readable"] and by_id[knowledge["app"]]["writable"]
    assert knowledge["sales"] not in by_id
    # vetorsales não tem concessão para a base global
    sales = client.get("/v1/knowledge/bases", headers=auth_h(ktokens["ks"], "t-200")).json()
    assert [b["id"] for b in sales] == [knowledge["sales"]]
    # escrita em base global pela API é proibida, mesmo com todas as permissões
    r = client.post("/v1/knowledge/documents", headers=auth_h(ktokens["kw"], "t-100"),
                    files={"file": ("x.txt", b"tentativa de escrita global")},
                    data={"knowledge_base_id": str(knowledge["global"])})
    assert r.status_code == 403


@pytest.mark.parametrize(
    ("method", "path", "body", "token", "tenant", "expected"),
    [
        ("post", S, {"query": "pix"}, "a", "t-100", 403),            # sem knowledge:search
        ("get", "/v1/knowledge/bases", None, "a", "t-100", 403),     # sem knowledge:read
        ("post", "/v1/knowledge/bases", {"slug": "x", "name": "x"}, "kr", "t-100", 403),  # sem manage
        ("post", S, {"query": "pix"}, "kr", "t-101", 403),           # tenant não concedido
        ("post", S, {"query": "pix"}, "kw", "t-200", 403),           # tenant de outra aplicação
        ("post", S, {"query": "pix"}, None, "t-100", 401),
        ("post", S, {"query": "pix"}, "disabled", "t-100", 401),
        ("post", S, {"query": "pix"}, "kw", "tenant inválido", 422),
    ],
)
def test_permissions(client: TestClient, tokens: dict[str, str], ktokens: dict[str, str], knowledge: dict[str, int],
                     method: str, path: str, body: dict | None, token: str | None, tenant: str, expected: int) -> None:
    all_tokens = {**tokens, **ktokens}
    headers = {"X-Tenant-ID": tenant.replace("á", "a")}
    if token:
        headers["Authorization"] = f"Bearer {all_tokens[token]}"
    r = getattr(client, method)(path, headers=headers, **({"json": body} if body is not None else {}))
    assert r.status_code == expected, r.text


def test_missing_tenant_header_is_422(client: TestClient, ktokens: dict[str, str]) -> None:
    r = client.post(S, json={"query": "pix"}, headers={"Authorization": f"Bearer {ktokens['kw']}"})
    assert r.status_code == 422


def test_writer_cannot_create_base_without_manage(client: TestClient, ktokens: dict[str, str],
                                                  knowledge: dict[str, int]) -> None:
    with Session(build_engine(migrator_settings())) as s, s.begin():
        s.execute(text("UPDATE vetorml.api_clients SET permissions = '{knowledge:write,knowledge:read}' "
                       "WHERE name = 'k-reader'"))
    try:
        h = auth_h(ktokens["kr"], "t-100")
        assert client.post("/v1/knowledge/bases", json={"slug": "y", "name": "y"}, headers=h).status_code == 403
        # write sem manage: escreve na base do tenant, mas não na base da aplicação
        ok = client.post("/v1/knowledge/documents", headers=h, files={"file": ("w.txt", b"texto do tenant para teste")},
                         data={"knowledge_base_id": str(knowledge["tenant"])})
        assert ok.status_code == 202
        no = client.post("/v1/knowledge/documents", headers=h, files={"file": ("w.txt", b"texto da aplicacao para teste")},
                         data={"knowledge_base_id": str(knowledge["app"])})
        assert no.status_code == 403
    finally:
        with Session(build_engine(migrator_settings())) as s, s.begin():
            s.execute(text("UPDATE vetorml.api_clients SET permissions = '{knowledge:read,knowledge:search}' "
                           "WHERE name = 'k-reader'"))


def test_duplicate_base_slug_conflict(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int]) -> None:
    r = client.post("/v1/knowledge/bases", json={"slug": "clinica", "name": "Dup"}, headers=auth_h(ktokens["kw"], "t-100"))
    assert r.status_code == 409
    # mesmo slug em outro tenant é outra base
    r = client.post("/v1/knowledge/bases", json={"slug": "clinica", "name": "Outra"}, headers=auth_h(ktokens["kw"], "t-101"))
    assert r.status_code == 201


def test_rls_blocks_direct_queries(api_conn: object, knowledge: dict[str, int]) -> None:
    """Mesmo com uma consulta SQL errada na aplicação, o banco não devolve linhas de outro escopo."""
    assert scalar(api_conn, "SELECT count(*) FROM vetorml.knowledge_chunks") == 0  # sem escopo: nada
    api_conn.execute(text("SELECT set_config('vetorml.application', 'vetorleads', true), "  # type: ignore[attr-defined]
                          "set_config('vetorml.tenant_id', 't-101', true)"))
    assert scalar(api_conn, f"SELECT count(*) FROM vetorml.knowledge_chunks WHERE knowledge_base_id = {knowledge['tenant']}") == 0
    assert scalar(api_conn, f"SELECT count(*) FROM vetorml.knowledge_documents WHERE id = {knowledge['doc:segredo']}") == 0
    assert scalar(api_conn, f"SELECT count(*) FROM vetorml.knowledge_chunks WHERE knowledge_base_id = {knowledge['global']}") > 0


def test_api_role_cannot_delete_or_write_global(api_conn: object, knowledge: dict[str, int]) -> None:
    from sqlalchemy.exc import DBAPIError

    with pytest.raises(DBAPIError, match="permission denied"):
        scalar(api_conn, "DELETE FROM vetorml.knowledge_chunks RETURNING 1")


def test_api_role_rls_rejects_global_base(api_conn: object) -> None:
    from sqlalchemy.exc import DBAPIError

    api_conn.execute(text("SELECT set_config('vetorml.application', 'vetorleads', true), "  # type: ignore[attr-defined]
                          "set_config('vetorml.tenant_id', 't-100', true)"))
    with pytest.raises(DBAPIError, match="row-level security"):
        scalar(api_conn, "INSERT INTO vetorml.knowledge_bases (scope, slug, name, created_by) "
                         "VALUES ('global', 'hack', 'hack', 'x') RETURNING id")


def test_search_logs_do_not_store_query_text(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int]) -> None:
    q = "consulta-sentinela-xyz sobre boletos"
    search(client, ktokens["kw"], "t-100", q)
    cols = mig_scalar("SELECT string_agg(column_name, ',') FROM information_schema.columns "
                      "WHERE table_name = 'knowledge_search_logs'")
    assert "query_sha256" in str(cols) and "query," not in f"{cols},"
    import hashlib

    assert mig_scalar("SELECT count(*) FROM vetorml.knowledge_search_logs WHERE query_sha256 = :h AND query_chars = :n",
                      h=hashlib.sha256(q.encode()).hexdigest(), n=len(q)) == 1
    assert mig_scalar("SELECT count(*) FROM vetorml.knowledge_audit_log WHERE action = 'document.upload'") >= 5


def test_rate_limit(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int],
                    monkeypatch: pytest.MonkeyPatch) -> None:
    from vetorml import ratelimit

    ratelimit.reset()
    monkeypatch.setattr(ratelimit, "_limit_for", lambda _p: ("read", 3))
    h = auth_h(ktokens["kr"], "t-100")
    codes = [client.get("/v1/knowledge/bases", headers=h).status_code for _ in range(5)]
    assert codes[:3] == [200, 200, 200] and codes[3] == 429
    r = client.get("/v1/knowledge/bases", headers=h)
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1
    ratelimit.reset()


# ---------------------------------------------------------------- busca

def test_search_modes_and_no_evidence(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int]) -> None:
    q = "Perdi o boleto, onde emito outro?"
    for mode in ("hybrid", "vector", "text"):
        # No modo só-texto a cobertura lexical desta pergunta é baixa (só "boleto"): vem abaixo do limiar.
        out = search(client, ktokens["kw"], "t-100", q, mode=mode, include_below_threshold=mode == "text")
        assert mode == "text" or not out["no_evidence"], (mode, out)
        assert "segunda via" in out["results"][0]["source"]["section"].lower(), (mode, out["results"][0])
    out = search(client, ktokens["kw"], "t-100", "Qual é a capital da Austrália?")
    assert out["no_evidence"] is True and out["results"] == [] and out["message"]
    weak = search(client, ktokens["kw"], "t-100", "Qual é a capital da Austrália?", include_below_threshold=True)
    assert weak["results"] and all(x["evidence"] is False for x in weak["results"])
    assert out["model"] == {"name": "multilingual-e5-small", "revision": "614241f622f53c4eeff9890bdc4f31cfecc418b3",
                            "dimension": 384}
    assert set(out["timings_ms"]) == {"embedding", "database", "total"}


def test_search_filter_by_base(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int]) -> None:
    out = search(client, ktokens["kw"], "t-100", "Dá para pagar com Pix?", knowledge_base_ids=[knowledge["app"]],
                 include_below_threshold=True)
    assert out["knowledge_base_ids"] == [knowledge["app"]]
    assert all(x["knowledge_base_id"] == knowledge["app"] for x in out["results"])


def test_text_search_ignores_accents(client: TestClient, ktokens: dict[str, str], knowledge: dict[str, int]) -> None:
    out = search(client, ktokens["kw"], "t-100", "restauracao backup", mode="text")
    assert out["results"] and out["results"][0]["source"]["document_id"] == knowledge["doc:vetoros"]


def test_pgvector_enforces_active_model_dimension(knowledge: dict[str, int]) -> None:
    engine = build_engine(migrator_settings())
    try:
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT extversion FROM pg_extension WHERE extname = 'vector'"))
            dimensions = connection.execute(text("""
                SELECT DISTINCT vector_dims(c.embedding), m.dimension
                FROM vetorml.knowledge_chunks c
                JOIN vetorml.embedding_models m ON m.id = c.embedding_model_id
                WHERE m.active
            """)).all()
            assert dimensions == [(384, 384)]
            with pytest.raises(DBAPIError, match="dimensão do embedding incompatível"):
                connection.execute(text("""
                    UPDATE vetorml.knowledge_chunks SET embedding = '[1,2,3]'::vector
                    WHERE id = (SELECT min(id) FROM vetorml.knowledge_chunks)
                """))
    finally:
        engine.dispose()
