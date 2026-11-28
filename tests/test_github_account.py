"""Personal GitHub account linking: verified token, private storage, repository picker and creation."""

import json
import os
import stat
import pytest
from fastapi import HTTPException
from backend.api import github_account, repositories
from backend.core.config import settings
from backend.services import github_connections as connections
from tests.test_repository_workspace import FakeGitHub

AUTH = {"Authorization": "Bearer test-secret"}
TOKEN = "github_pat_test_value_not_a_real_credential"


class FakeAccount:
    created = []

    def __init__(self, token):
        self.token = token

    def user(self):
        if self.token == "revoked-token":
            raise HTTPException(502, "GitHub API returned 401: Bad credentials")
        return (
            {"login": "octo", "name": "Octo Cat", "html_url": "https://github.com/octo", "avatar_url": ""},
            {"x-oauth-scopes": ""},
        )

    def repositories(self):
        return [
            {
                "full_name": "octo/private-app",
                "private": True,
                "default_branch": "main",
                "html_url": "https://github.com/octo/private-app",
                "permissions": {"push": True},
            }
        ]

    def create_repository(self, name, private, description=""):
        FakeAccount.created.append({"name": name, "private": private, "description": description})
        return {"full_name": "octo/" + name, "html_url": "https://github.com/octo/" + name}


@pytest.fixture
def github(client, monkeypatch, tmp_path):
    store = tmp_path / "github-credentials.json"
    monkeypatch.setattr(settings(), "github_credentials_file", str(store))
    monkeypatch.setattr(settings(), "kube_write_config", "")
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    monkeypatch.setattr(github_account, "GitHubAccountClient", FakeAccount)
    FakeAccount.created = []
    tokens = []

    def repository_service(repository=None, token=None):
        tokens.append(token)
        fake = FakeGitHub()
        fake.repo = repository
        return fake

    monkeypatch.setattr(repositories, "GitHubService", repository_service)
    return store, tokens


def link(client, headers=AUTH, token=TOKEN):
    return client.post("/api/github/account", json={"token": token}, headers=headers)


def test_account_routes_require_workspace_access(client):
    assert client.get("/api/github/account").status_code == 401
    assert client.post("/api/github/account", json={"token": TOKEN}).status_code == 401


def test_link_verifies_token_and_keeps_it_out_of_responses_and_sqlite(client, github):
    store, _ = github
    assert client.get("/api/github/account", headers=AUTH).json()["connected"] is False
    result = link(client)
    assert result.status_code == 201, result.text
    assert result.json()["login"] == "octo"
    assert result.json()["html_url"] == "https://github.com/octo"
    assert result.json()["token_kind"] == "fine-grained"
    assert TOKEN not in result.text
    current = client.get("/api/github/account", headers=AUTH)
    assert current.json()["connected"] is True and TOKEN not in current.text
    assert stat.S_IMODE(os.stat(store).st_mode) == 0o600
    assert TOKEN in json.loads(store.read_text()).values()
    from contextlib import contextmanager
    from backend.main import app
    from backend.core.database import get_db
    from backend.models.tables import GitHubAccount

    with contextmanager(app.dependency_overrides[get_db])() as db:
        row = db.get(GitHubAccount, connections.account_id("local-admin"))
        assert TOKEN not in json.dumps({c.name: str(getattr(row, c.name)) for c in row.__table__.columns})


def test_rejected_or_malformed_token_is_not_stored(client, github):
    store, _ = github
    assert link(client, token="revoked-token").status_code == 403
    assert link(client, token="two words").status_code == 422
    assert not store.exists()
    assert client.get("/api/github/account", headers=AUTH).json()["connected"] is False


def test_pick_and_create_repositories_through_the_account(client, github):
    _, tokens = github
    assert client.get("/api/github/account/repositories", headers=AUTH).status_code == 409
    link(client)
    listed = client.get("/api/github/account/repositories", headers=AUTH).json()
    assert listed[0]["full_name"] == "octo/private-app" and listed[0]["connection_id"] is None
    connected = client.post(
        "/api/github/account/repositories/connect", json={"repository": "octo/private-app"}, headers=AUTH
    )
    assert connected.status_code == 201, connected.text
    assert connected.json()["credential"] == "your GitHub account"
    assert tokens[-1] == TOKEN
    again = client.post(
        "/api/github/account/repositories/connect", json={"repository": "octo/private-app"}, headers=AUTH
    )
    assert again.json()["id"] == connected.json()["id"]
    listed = client.get("/api/github/account/repositories", headers=AUTH).json()
    assert listed[0]["connection_id"] == connected.json()["id"]
    created = client.post("/api/github/account/repositories", json={"name": "new-app", "private": True}, headers=AUTH)
    assert created.status_code == 201, created.text
    assert created.json()["repository"] == "octo/new-app"
    assert FakeAccount.created == [{"name": "new-app", "private": True, "description": ""}]
    assert client.post("/api/github/account/repositories", json={"name": "../escape"}, headers=AUTH).status_code == 422
    names = [row["repository"] for row in client.get("/api/repositories/connections", headers=AUTH).json()]
    assert set(names) == {"octo/private-app", "octo/new-app"}


def test_disconnect_removes_token_and_relinking_revives_connections(client, github):
    store, _ = github
    link(client)
    connected = client.post(
        "/api/github/account/repositories/connect", json={"repository": "octo/private-app"}, headers=AUTH
    ).json()
    assert client.delete("/api/github/account", headers=AUTH).json()["connected"] is False
    assert TOKEN not in store.read_text()
    listed = client.get("/api/repositories/connections", headers=AUTH).json()
    assert [row["available"] for row in listed] == [False]
    from contextlib import contextmanager
    from backend.main import app
    from backend.core.database import get_db
    from backend.models.tables import GitHubConnection

    with contextmanager(app.dependency_overrides[get_db])() as db:
        row = db.get(GitHubConnection, connected["id"])
        with pytest.raises(HTTPException) as error:
            connections.connection_token(db, row)
        assert error.value.status_code == 409
    link(client)
    with contextmanager(app.dependency_overrides[get_db])() as db:
        assert connections.connection_token(db, db.get(GitHubConnection, connected["id"])) == TOKEN
    assert client.get("/api/repositories/connections", headers=AUTH).json()[0]["available"] is True


def test_accounts_and_connections_are_private_per_user(client, github, monkeypatch):
    monkeypatch.setattr(
        settings(),
        "access_users_json",
        json.dumps(
            {
                "alice": {"token": "alice-token", "role": "developer"},
                "bob": {"token": "bob-token", "role": "developer"},
                "ops": {"token": "ops-token", "role": "operator"},
            }
        ),
    )
    bob, alice, ops = ({"Authorization": f"Bearer {name}-token"} for name in ["bob", "alice", "ops"])
    assert link(client, headers=bob).status_code == 201
    connection = client.post(
        "/api/github/account/repositories/connect", json={"repository": "octo/private-app"}, headers=bob
    ).json()
    assert client.get("/api/github/account", headers=alice).json()["connected"] is False
    assert client.get("/api/repositories/connections", headers=alice).json() == []
    assert client.get(f"/api/repositories/connections/{connection['id']}/tree", headers=alice).status_code == 404
    monkeypatch.setattr(repositories.connections, "service", lambda *a: FakeGitHub())
    assert client.get(f"/api/repositories/connections/{connection['id']}/tree", headers=bob).status_code == 200
    assert [r["id"] for r in client.get("/api/repositories/connections", headers=ops).json()] == [connection["id"]]


def test_over_broad_classic_token_is_flagged(client, github, monkeypatch):
    monkeypatch.setattr(
        FakeAccount,
        "user",
        lambda self: (
            {"login": "octo", "html_url": "https://github.com/octo"},
            {"x-oauth-scopes": "repo, admin:org, workflow"},
        ),
    )
    warnings = link(client).json()["warnings"]
    assert any("admin:org" in warning for warning in warnings)
    assert not any("workflow" in warning.split("(")[1].split(")")[0] for warning in warnings)
