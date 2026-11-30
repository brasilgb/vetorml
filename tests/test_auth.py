from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import ProgrammingError

from tests.conftest import scalar

URL = "/v1/applications/{app}/tenants/{tenant}/scope"


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_own_scope_allowed(client: TestClient, tokens: dict[str, str]) -> None:
    r = client.get(URL.format(app="vetorleads", tenant="t-100"), headers=auth(tokens["a"]))
    assert r.status_code == 200
    assert r.json() == {"allowed": True, "client": "test-a", "application": "vetorleads", "tenant_id": "t-100"}
    r = client.get(URL.format(app="vetorsales", tenant="t-200"), headers=auth(tokens["b"]))
    assert r.status_code == 200


@pytest.mark.parametrize(
    ("token_key", "app", "tenant"),
    [
        ("a", "vetorleads", "t-200"),  # outro tenant
        ("a", "vetorsales", "t-100"),  # outra aplicação
        ("a", "vetorsales", "t-200"),  # escopo inteiro de B
        ("b", "vetorleads", "t-100"),  # escopo de A
        ("a", "vetorleads", "t-999"),  # tenant inexistente
    ],
)
def test_foreign_scope_forbidden(client: TestClient, tokens: dict[str, str], token_key: str, app: str, tenant: str) -> None:
    r = client.get(URL.format(app=app, tenant=tenant), headers=auth(tokens[token_key]))
    assert r.status_code == 403


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer vml_nao-existe"},
        {"Authorization": "Bearer outro-formato"},
        {"Authorization": "Basic dXNlcjpwYXNz"},
    ],
)
def test_missing_or_invalid_credential(client: TestClient, tokens: dict[str, str], headers: dict[str, str]) -> None:
    r = client.get(URL.format(app="vetorleads", tenant="t-100"), headers=headers)
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == "Bearer"


def test_disabled_credential_is_401(client: TestClient, tokens: dict[str, str]) -> None:
    r = client.get(URL.format(app="vetorleads", tenant="t-100"), headers=auth(tokens["disabled"]))
    assert r.status_code == 401


def test_invalid_scope_format_is_422(client: TestClient, tokens: dict[str, str]) -> None:
    r = client.get(URL.format(app="VetorLeads", tenant="t-100"), headers=auth(tokens["a"]))
    assert r.status_code == 422


def test_api_role_is_read_only(api_conn: object) -> None:
    assert scalar(api_conn, "SELECT current_user") == "vetorml_api"
    with pytest.raises(ProgrammingError, match="permission denied"):
        scalar(api_conn, "INSERT INTO vetorml.applications (slug, name) VALUES ('x', 'x') RETURNING slug")


def test_api_role_cannot_create_objects(api_conn: object) -> None:
    with pytest.raises(ProgrammingError, match="permission denied"):
        scalar(api_conn, "CREATE TABLE vetorml.hack (id int) ; SELECT 1")
