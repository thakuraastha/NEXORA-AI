"""Private source access, precise approval and safe PR publication boundaries."""

import base64
import pytest
from backend.api import repositories

AUTH = {"Authorization": "Bearer test-secret"}


class FakeGitHub:
    repo = "owner/private"
    head = "a" * 40
    source = "def greet():\n    return 'hello'\n"

    def __init__(self):
        self.calls = []
        self.prs = []

    def request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        if method == "GET":
            if path == "":
                return {
                    "full_name": self.repo,
                    "default_branch": "main",
                    "owner": {"login": "owner"},
                    "permissions": {"pull": True, "push": True},
                }
            if path.startswith("git/ref/heads/"):
                return {"object": {"sha": self.head}}
            if path.startswith("commits/"):
                return {"sha": self.head}
            if path.startswith("git/commits/"):
                return {"tree": {"sha": "tree"}}
            if path.startswith("git/trees/"):
                return {"tree": [{"path": "app/main.py", "type": "blob", "mode": "100644", "size": len(self.source)}]}
            if path.startswith("contents/"):
                return {
                    "type": "file",
                    "size": len(self.source),
                    "encoding": "base64",
                    "content": base64.b64encode(self.source.encode()).decode(),
                }
            if path == "pulls":
                return self.prs
        if path == "pulls":
            pr = {"html_url": "https://github.com/owner/private/pull/7"}
            self.prs.append(pr)
            return pr
        return {"sha": "b" * 40}


@pytest.fixture
def repository(client, monkeypatch):
    fake = FakeGitHub()
    monkeypatch.setattr(repositories, "GitHubService", lambda **kw: fake)
    monkeypatch.setattr(repositories.connections, "service", lambda *a: fake)
    created = client.post(
        "/api/repositories/connections",
        json={"repository": "https://github.com/owner/private", "use_workspace_credential": True},
        headers=AUTH,
    )
    assert created.status_code == 201
    return created.json()["id"], fake


def proposal(client, identifier):
    result = client.post(
        f"/api/repositories/connections/{identifier}/changes",
        json={
            "title": "Improve greeting output",
            "base_branch": "main",
            "expected_commit": "a" * 40,
            "files": {"app/main.py": "def greet():\n    return 'goodbye'\n"},
        },
        headers=AUTH,
    )
    assert result.status_code == 201, result.text
    return result.json()


def test_private_connection_tree_and_snapshot_read(client, repository):
    identifier, _ = repository
    tree = client.get(f"/api/repositories/connections/{identifier}/tree", headers=AUTH).json()
    assert tree["commit"] == "a" * 40
    value = client.get(
        f"/api/repositories/connections/{identifier}/file",
        params={"path": "app/main.py", "commit": tree["commit"]},
        headers=AUTH,
    )
    assert "hello" in value.json()["source"]
    assert client.get("/api/repositories/connections").status_code == 401


def test_pat_never_returned_or_saved_in_sqlite(client, monkeypatch):
    fake = FakeGitHub()
    monkeypatch.setattr(repositories, "GitHubService", lambda **kw: fake)
    stored = {}
    monkeypatch.setattr(repositories.connections, "save_token", lambda key, token: stored.update({key: token}))
    token = "test-private-token-not-a-real-credential"
    result = client.post(
        "/api/repositories/connections",
        json={"repository": "owner/private", "use_workspace_credential": False, "token": token},
        headers=AUTH,
    )
    assert result.status_code == 201
    assert list(stored.values()) == [token]
    assert token not in result.text
    assert token not in client.get("/api/repositories/connections", headers=AUTH).text


@pytest.mark.parametrize(
    "url",
    [
        "https://attacker.invalid/owner/repo",
        "https://secret@github.com/owner/repo",
        "https://github.com/owner/repo?token=secret",
        "owner/../repo",
        "file:///tmp/repo",
    ],
)
def test_repository_url_cannot_redirect_credentials(client, url):
    result = client.post("/api/repositories/connections", json={"repository": url}, headers=AUTH)
    assert result.status_code == 422


def test_exact_diff_approval_publishes_only_review_branch_and_replays_safely(client, repository):
    identifier, gh = repository
    change = proposal(client, identifier)
    assert "-    return 'hello'" in change["diff"]
    assert "+    return 'goodbye'" in change["diff"]
    assert not any(method == "POST" for method, _, _ in gh.calls)
    endpoint = f"/api/repositories/changes/{change['id']}/approve"
    assert (
        client.post(
            endpoint, json={"approval_hash": change["approval_hash"], "approved": False}, headers=AUTH
        ).status_code
        == 409
    )
    assert client.post(endpoint, json={"approval_hash": "0" * 64, "approved": True}, headers=AUTH).status_code == 409
    result = client.post(endpoint, json={"approval_hash": change["approval_hash"], "approved": True}, headers=AUTH)
    assert result.status_code == 200
    assert result.json()["status"] == "published"
    refs = [body["json"]["ref"] for method, path, body in gh.calls if method == "POST" and path == "git/refs"]
    assert len(refs) == 1 and refs[0].startswith("refs/heads/nexora-change-")
    assert (
        client.post(
            endpoint, json={"approval_hash": change["approval_hash"], "approved": True}, headers=AUTH
        ).status_code
        == 200
    )
    assert len([c for c in gh.calls if c[:2] == ("POST", "pulls")]) == 1


def test_remote_base_change_blocks_approved_push(client, repository):
    identifier, gh = repository
    change = proposal(client, identifier)
    gh.head = "c" * 40
    result = client.post(
        f"/api/repositories/changes/{change['id']}/approve",
        json={"approval_hash": change["approval_hash"], "approved": True},
        headers=AUTH,
    )
    assert result.status_code == 409
    assert not any(method == "POST" for method, _, _ in gh.calls)


def test_invalid_python_change_never_reaches_review_or_github(client, repository):
    identifier, gh = repository
    result = client.post(
        f"/api/repositories/connections/{identifier}/changes",
        json={
            "title": "Broken proposal",
            "base_branch": "main",
            "expected_commit": "a" * 40,
            "files": {"app/main.py": "def invalid(:"},
        },
        headers=AUTH,
    )
    assert result.status_code == 422
    assert not any(method == "POST" for method, _, _ in gh.calls)


def test_private_deadcode_removal_publishes_only_after_exact_human_approval(client, repository):
    import difflib
    import hashlib
    import uuid
    from contextlib import contextmanager
    from backend.main import app
    from backend.core.database import get_db
    from backend.models.tables import DeadScan, DeadPatch

    identifier, gh = repository
    gh.source += "\ndef _unused():\n    return 3\n"
    after = "def greet():\n    return 'hello'\n"
    difference = "".join(
        difflib.unified_diff(
            gh.source.splitlines(True), after.splitlines(True), fromfile="a/app/main.py", tofile="b/app/main.py"
        )
    )
    sid, pid = uuid.uuid4().hex, uuid.uuid4().hex
    with contextmanager(app.dependency_overrides[get_db])() as db:
        db.add(
            DeadScan(
                id=sid,
                source_key="github:fixture",
                status="completed",
                configuration={"mode": "github", "connection_id": identifier, "branch": "main"},
                sources={"app/main.py": gh.source},
                provenance={"commit": gh.head},
            )
        )
        db.add(
            DeadPatch(
                id=pid,
                scan_id=sid,
                finding_ids=[],
                diff=difference,
                modified_files={"app/main.py": after},
                validation={},
            )
        )
        db.commit()
    endpoint = f"/api/dead-code/patches/{pid}/publish"
    body = {"approved": True, "patch_hash": hashlib.sha256(difference.encode()).hexdigest()}
    assert client.post(endpoint, json={**body, "approved": False}, headers=AUTH).status_code == 409
    assert not any(method == "POST" for method, _, _ in gh.calls)
    result = client.post(endpoint, json=body, headers=AUTH)
    assert result.status_code == 200, result.text
    assert result.json()["pull_request_url"].endswith("/pull/7")
    assert client.post(endpoint, json=body, headers=AUTH).status_code == 200
    assert len([call for call in gh.calls if call[:2] == ("POST", "pulls")]) == 1


def test_repository_metadata_uses_exact_github_endpoint(monkeypatch):
    import httpx
    from backend.services.github_service import GitHubService

    seen = []

    def respond(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={"full_name": "owner/private"})

    gh = GitHubService(repository="owner/private", token="test-token")
    client_type = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client_type(**kw, transport=httpx.MockTransport(respond)))
    assert gh.request("GET", "")["full_name"] == "owner/private"
    assert seen == ["https://api.github.com/repos/owner/private"]


def test_github_http_errors_are_counted_as_errors(monkeypatch):
    import httpx
    from fastapi import HTTPException
    from backend.services.github_service import GitHubService
    from backend.core.telemetry import OUTCOMES

    metric = OUTCOMES.labels("github", "error")
    before = metric._value.get()
    gh = GitHubService(repository="owner/private", token="test-token")
    client_type = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client_type(**kw, transport=httpx.MockTransport(lambda request: httpx.Response(404, json={"message": "Not Found"}))))
    with pytest.raises(HTTPException):
        gh.request("GET", "")
    assert metric._value.get() == before + 1
