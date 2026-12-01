"""Multi-tenant Phase 1: the owner keeps their access, a developer registers on their own, tokens are personal,
hashed, revocable and expiring, and neither account can reach the other's projects or GitHub credentials."""
from contextlib import contextmanager
from datetime import timedelta

import pytest

OWNER = {"Authorization": "Bearer test-secret"}


def bearer(token):
    return {"Authorization": "Bearer " + token}


@pytest.fixture(autouse=True)
def open_registration(monkeypatch):
    from backend.core.config import settings
    from backend.services import accounts

    monkeypatch.setattr(settings(), "registration_open", True)
    monkeypatch.setattr(settings(), "registration_max_users", 25)
    monkeypatch.setattr(settings(), "registration_per_hour", 50)
    accounts._register_times.clear()


def register(client, name):
    result = client.post("/api/auth/register", json={"username": name})
    assert result.status_code == 201, result.text
    return result.json()


def session(client):
    from backend.core.database import get_db
    from backend.main import app

    return contextmanager(app.dependency_overrides[get_db])()


def test_developer_registers_and_gets_an_independent_workspace_and_a_token_shown_once(client):
    dev = register(client, "dev-one")
    assert dev["token"].startswith("nxr_") and dev["workspace"]["role"] == "admin"
    me = client.get("/api/auth/whoami", headers=bearer(dev["token"])).json()
    assert (me["actor"], me["platform_owner"], me["workspace_role"]) == ("dev-one", False, "admin")
    assert me["workspace_id"] != 1, "a developer never lands in the owner's workspace"
    # The value is never stored or returned again: only a hash and a short prefix.
    listed = client.get("/api/auth/tokens", headers=bearer(dev["token"])).json()
    assert [t["prefix"] for t in listed] == [dev["token"][:12]] and "token" not in listed[0]
    from backend.models.tables import AccessToken

    with session(client) as db:
        row = db.get(AccessToken, dev["token_id"])
        assert row.token_hash != dev["token"] and dev["token"] not in row.token_hash
    assert client.post("/api/auth/register", json={"username": "dev-one"}).status_code == 409
    for reserved in ["local-admin", "admin", "root", "Bad_Name", "ab"]:
        assert client.post("/api/auth/register", json={"username": reserved}).status_code == 422


def test_owner_token_keeps_working_from_any_device_and_owns_existing_data(client):
    """Criterion 1 and 12: the existing owner credential is unchanged and sees the pre-existing projects."""
    created = client.post("/api/projects", json={"project_name": "owner-app"}, headers=OWNER).json()
    assert created["workspace_id"] == 1
    me = client.get("/api/auth/whoami", headers=OWNER).json()
    assert (me["actor"], me["role"], me["platform_owner"], me["workspace_id"]) == ("local-admin", "operator", True, 1)
    assert [p["name"] for p in client.get("/api/projects", headers=OWNER).json()] == ["owner-app"]
    # The owner can also mint personal tokens for other devices; they act exactly as the owner.
    token = client.post("/api/auth/tokens", json={"name": "laptop"}, headers=OWNER).json()["token"]
    assert [p["name"] for p in client.get("/api/projects", headers=bearer(token)).json()] == ["owner-app"]
    assert client.get("/api/auth/whoami", headers=bearer(token)).json()["platform_owner"] is True


def test_projects_are_isolated_between_workspaces_in_both_directions(client):
    """Criterion 9: neither user reaches the other's projects, including by guessing an id."""
    owner_project = client.post("/api/projects", json={"project_name": "owner-app"}, headers=OWNER).json()
    dev = register(client, "dev-two")
    dev_project = client.post("/api/projects", json={"project_name": "dev-app"}, headers=bearer(dev["token"])).json()
    assert dev_project["workspace_id"] == dev["workspace"]["id"]
    assert [p["name"] for p in client.get("/api/projects", headers=bearer(dev["token"])).json()] == ["dev-app"]
    assert [p["name"] for p in client.get("/api/projects", headers=OWNER).json()] == ["owner-app"]
    for path in [f"/api/projects/{owner_project['id']}", f"/api/projects/{owner_project['id']}/bundle",
                 f"/api/projects/{owner_project['id']}/review"]:
        assert client.get(path, headers=bearer(dev["token"])).status_code == 404, path
    assert client.patch(f"/api/projects/{owner_project['id']}", json={"description": "x"},
                        headers=bearer(dev["token"])).status_code == 404
    assert client.delete(f"/api/projects/{owner_project['id']}", headers=bearer(dev["token"])).status_code == 404
    assert client.get(f"/api/projects/{dev_project['id']}", headers=OWNER).status_code == 404
    # Anonymous visitors see no workspace's projects.
    assert client.get("/api/projects").json() == []
    assert client.get(f"/api/projects/{owner_project['id']}").status_code == 404


def test_platform_operations_stay_with_the_platform_owner(client):
    dev = register(client, "dev-three")
    for method, path in [("get", "/api/healing/runs"), ("get", "/api/audit"), ("get", "/api/backups"),
                         ("post", "/api/backups"), ("get", "/api/research/baseline"),
                         ("post", "/api/deployments/nexora-app/rollback"), ("post", "/api/pipelines/sync")]:
        response = getattr(client, method)(path, headers=bearer(dev["token"]))
        assert response.status_code == 403, (method, path, response.status_code)


def test_revoked_and_expired_tokens_lose_access_immediately(client):
    """Criterion 10."""
    dev = register(client, "dev-four")
    second = client.post("/api/auth/tokens", json={"name": "ci", "days": 30}, headers=bearer(dev["token"])).json()
    assert client.get("/api/auth/whoami", headers=bearer(second["token"])).status_code == 200
    assert client.delete(f"/api/auth/tokens/{second['id']}", headers=bearer(dev["token"])).json()["revoked"] is True
    assert client.get("/api/auth/whoami", headers=bearer(second["token"])).status_code == 401
    assert client.get("/api/projects", headers=bearer(second["token"])).json() == []
    # Rotation: the new token works, the old one stops at once.
    rotated = client.post(f"/api/auth/tokens/{dev['token_id']}/rotate", headers=bearer(dev["token"])).json()
    assert client.get("/api/auth/whoami", headers=bearer(dev["token"])).status_code == 401
    assert client.get("/api/auth/whoami", headers=bearer(rotated["token"])).status_code == 200
    # Expiry.
    from backend.models.tables import AccessToken
    from backend.services.accounts import now

    with session(client) as db:
        row = db.get(AccessToken, rotated["id"])
        row.expires_at = now() - timedelta(seconds=1)
        db.commit()
    assert client.get("/api/auth/whoami", headers=bearer(rotated["token"])).status_code == 401
    # Logout revokes the token it was called with.
    third = register(client, "dev-five")
    assert client.post("/api/auth/logout", headers=bearer(third["token"])).json()["revoked"] is True
    assert client.get("/api/auth/whoami", headers=bearer(third["token"])).status_code == 401


def test_a_user_cannot_list_revoke_or_rotate_another_users_tokens(client):
    alice, bob = register(client, "alice-dev"), register(client, "bob-dev")
    assert all(t["id"] != bob["token_id"] for t in client.get("/api/auth/tokens", headers=bearer(alice["token"])).json())
    assert client.delete(f"/api/auth/tokens/{bob['token_id']}", headers=bearer(alice["token"])).status_code == 404
    assert client.post(f"/api/auth/tokens/{bob['token_id']}/rotate", headers=bearer(alice["token"])).status_code == 404
    assert client.get("/api/auth/whoami", headers=bearer(bob["token"])).status_code == 200


def test_read_only_tokens_cannot_change_anything(client):
    dev = register(client, "dev-read")
    read = client.post("/api/auth/tokens", json={"name": "viewer", "scope": "read"}, headers=bearer(dev["token"])).json()
    assert client.get("/api/projects", headers=bearer(read["token"])).status_code == 200
    assert client.post("/api/projects", json={"project_name": "nope"}, headers=bearer(read["token"])).status_code == 403
    assert client.post("/api/auth/tokens", json={"name": "x"}, headers=bearer(read["token"])).status_code == 403


def test_registration_guards(client, monkeypatch):
    from backend.core.config import settings
    from backend.services import accounts

    monkeypatch.setattr(settings(), "registration_per_hour", 2)
    accounts._register_times.clear()
    register(client, "rate-one")
    register(client, "rate-two")
    assert client.post("/api/auth/register", json={"username": "rate-three"}).status_code == 429
    accounts._register_times.clear()
    monkeypatch.setattr(settings(), "registration_max_users", 3)  # owner + two developers
    assert client.post("/api/auth/register", json={"username": "over-limit"}).status_code == 403
    monkeypatch.setattr(settings(), "registration_open", False)
    assert client.post("/api/auth/register", json={"username": "closed-one"}).status_code == 403


def test_github_never_falls_back_to_the_platform_credential_for_a_developer(client):
    """Spec 3: every GitHub operation uses the developer's own connection; no owner-token fallback."""
    dev = register(client, "dev-git")
    project = client.post("/api/projects", json={"project_name": "dev-repo"}, headers=bearer(dev["token"])).json()
    from fastapi import HTTPException

    from backend.core.tenancy import Principal, current
    from backend.services import github_connections

    principal = Principal(actor="dev-git", role="developer", workspace_id=dev["workspace"]["id"],
                          workspace_role="admin", platform=False)
    token = current.set(principal)
    try:
        with session(client) as db, pytest.raises(HTTPException) as refused:
            github_connections.project_service(db, project["id"])
        assert refused.value.status_code == 409
        with session(client) as db:
            assert github_connections.project_repository(db, project["id"]) == ""
        from backend.models.tables import GitHubConnection

        legacy = GitHubConnection(id="legacy", repository="owner/private", default_branch="main", account="",
                                  permissions={}, credential_ref="workspace", created_by="")
        assert not github_connections.visible(legacy, "dev-git", "developer"), "unowned rows use the owner's credential"
    finally:
        current.reset(token)
    assert github_connections.visible(legacy, "local-admin", "operator") is True


def test_github_device_flow_links_the_developers_own_account(client, monkeypatch):
    from backend.api import github_account
    from backend.core.config import settings

    monkeypatch.setattr(settings(), "github_oauth_client_id", "Ov23-test-client")
    calls = []

    def github_form(url, data):
        calls.append((url, dict(data)))
        if url.endswith("/login/device/code"):
            assert data == {"client_id": "Ov23-test-client", "scope": github_account.DEVICE_SCOPES}
            return {"device_code": "dev-code", "user_code": "ABCD-1234", "verification_uri": "https://github.com/login/device",
                    "interval": 5, "expires_in": 900}
        if len(calls) == 2:
            return {"error": "authorization_pending"}
        return {"access_token": "gho_devtoken", "token_type": "bearer", "scope": "repo,workflow,read:user"}

    monkeypatch.setattr(github_account, "github_form", github_form)
    stored = {}
    monkeypatch.setattr(github_account, "store_account",
                        lambda db, owner, token: stored.update(owner=owner, token=token) or {"connected": True, "login": "devhub"})
    dev, other = register(client, "dev-device"), register(client, "dev-other")
    started = client.post("/api/github/account/device", headers=bearer(dev["token"])).json()
    assert started["user_code"] == "ABCD-1234" and "device_code" not in started
    assert client.post("/api/github/account/device/poll", json={"flow": started["flow"]},
                       headers=bearer(other["token"])).status_code == 404, "a flow belongs to the user who started it"
    assert client.post("/api/github/account/device/poll", json={"flow": started["flow"]},
                       headers=bearer(dev["token"])).json()["status"] == "pending"
    linked = client.post("/api/github/account/device/poll", json={"flow": started["flow"]}, headers=bearer(dev["token"])).json()
    assert linked["status"] == "linked" and stored == {"owner": "dev-device", "token": "gho_devtoken"}
    assert all("client_secret" not in data for _, data in calls), "the device flow never needs the client secret"


def test_existing_database_upgrades_with_owner_data_kept(tmp_path):
    """Criterion 12 and 13: the migration keeps existing projects in the owner's workspace."""
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect, text

    from backend.core.config import ROOT
    from backend.core.migrations import HEAD, upgrade

    engine = create_engine("sqlite:///" + str(tmp_path / "nexora.db"))
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    with engine.connect() as connection:
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "0008_release_environment")
    with engine.begin() as connection:
        columns = {c["name"] for c in inspect(connection).get_columns("projects")}
        if "workspace_id" in columns:  # the baseline builds the current schema; rebuild the old shape
            connection.execute(text("DROP INDEX IF EXISTS ix_projects_workspace_id"))
            connection.execute(text("ALTER TABLE projects DROP COLUMN workspace_id"))
        for table in ("access_tokens", "workspace_members", "workspaces", "users"):
            connection.execute(text(f"DROP TABLE IF EXISTS {table}"))
        connection.execute(text("INSERT INTO projects (name, description, prompt, template, repository_url, files, "
                                "approved_hash, created_at) VALUES ('kept', '', '', 'fastapi-hello', '', '{}', '', "
                                "CURRENT_TIMESTAMP)"))
    upgrade(engine)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD
        assert connection.execute(text("SELECT name, workspace_id FROM projects")).one() == ("kept", 1)
        assert {"users", "workspaces", "workspace_members", "access_tokens"} <= set(inspect(connection).get_table_names())


def test_only_the_account_routes_of_the_api_are_published():
    """The CLI needs register/login/tokens/GitHub linking from any laptop; nothing else of the API is public."""
    import re
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[1]
    startup = (root / "deploy/gcp/vm_startup.sh").read_text()
    matchers = re.findall(r"@account path (.+)", startup)
    assert matchers == ["/api/auth/* /api/github/account /api/github/account/*"]
    assert startup.count("reverse_proxy $NODE_IP:30800") == 1, "only the @account handler reaches the backend"
    services = {d["metadata"]["name"]: d for d in yaml.safe_load_all((root / "deploy/gcp/access.yaml").read_text())}
    account = services["nexora-account-api-node"]["spec"]
    assert account["selector"] == {"app": "nexora-backend"} and account["ports"][0]["nodePort"] == 30800
    firewall = (root / "deploy/terraform/main.tf").read_text()
    assert "30800" not in firewall, "the account node port is reached by Caddy on the VM, never through the firewall"
