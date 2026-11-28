"""Developer flow on connected repositories: add/edit/delete in one PR, understand code, scoped dead-code scans."""

import json
import pytest
from backend.core.config import settings
from backend.api import repositories
from tests.test_repository_workspace import AUTH, FakeGitHub


@pytest.fixture
def repository(client, monkeypatch):
    fake = FakeGitHub()
    monkeypatch.setattr(repositories, "GitHubService", lambda **kw: fake)
    monkeypatch.setattr(repositories.connections, "service", lambda *a: fake)
    created = client.post(
        "/api/repositories/connections",
        json={"repository": "owner/private", "use_workspace_credential": True},
        headers=AUTH,
    )
    assert created.status_code == 201
    return created.json()["id"], fake


def change(client, identifier, files, title="Add health route and tidy"):
    return client.post(
        f"/api/repositories/connections/{identifier}/changes",
        json={"title": title, "base_branch": "main", "expected_commit": "a" * 40, "files": files},
        headers=AUTH,
    )


def test_one_proposal_can_add_edit_and_delete_files(client, repository):
    identifier, gh = repository
    result = change(
        client,
        identifier,
        {
            "app/health.py": "def health():\n    return {'status': 'ok'}\n",
            "app/main.py": None,
        },
    )
    assert result.status_code == 201, result.text
    body = result.json()
    assert body["summary"] == {"added": ["app/health.py"], "modified": [], "deleted": ["app/main.py"]}
    assert "--- /dev/null" in body["diff"] and "+++ /dev/null" in body["diff"]
    assert not any(method == "POST" for method, _, _ in gh.calls)
    approved = client.post(
        f"/api/repositories/changes/{body['id']}/approve",
        json={"approval_hash": body["approval_hash"], "approved": True},
        headers=AUTH,
    )
    assert approved.status_code == 200, approved.text
    tree = next(kwargs["json"]["tree"] for method, path, kwargs in gh.calls if (method, path) == ("POST", "git/trees"))
    assert {"path": "app/main.py", "mode": "100644", "type": "blob", "sha": None} in tree
    assert any(entry["path"] == "app/health.py" and entry["sha"] for entry in tree)
    blobs = [kwargs for method, path, kwargs in gh.calls if (method, path) == ("POST", "git/blobs")]
    assert len(blobs) == 1, "a deletion must not upload a blob"


@pytest.mark.parametrize(
    "files, message",
    [
        ({"app/missing.py": None}, "does not exist"),
        ({"app/new.py": "def broken(:\n"}, "must compile"),
        ({".github/workflows/ci.yml": "on: push"}, "workflow"),
        ({"app": "x"}, "directory"),
    ],
)
def test_invalid_additions_and_deletions_are_rejected_before_github_writes(client, repository, files, message):
    identifier, gh = repository
    result = change(client, identifier, files)
    assert result.status_code == 422 and message in result.text
    assert not any(method == "POST" for method, _, _ in gh.calls)


def test_outline_describes_structure_without_a_model(client, repository):
    identifier, gh = repository
    gh.source = '"""Greeting service."""\nimport os\n\n\nclass Greeter:\n    def hi(self):\n        return greet()\n\n\n@app.get("/hello")\ndef greet():\n    """Say hello."""\n    return "hello"\n'
    result = client.get(
        f"/api/repositories/connections/{identifier}/outline",
        params={"path": "app/main.py", "commit": "a" * 40},
        headers=AUTH,
    )
    assert result.status_code == 200, result.text
    outline = result.json()
    assert outline["doc"] == "Greeting service." and outline["imports"] == ["os"]
    names = {item["name"]: item for item in outline["symbols"]}
    assert set(names) == {"Greeter", "Greeter.hi", "greet"}
    assert names["greet"]["endpoints"] == ["GET /hello"] and names["greet"]["doc"] == "Say hello."
    assert "greet" in names["Greeter.hi"]["calls"]


def test_explain_is_grounded_read_only_and_reports_truncation(client, repository, monkeypatch):
    identifier, gh = repository
    seen = {}

    def fake_model(instruction, data, schema, model_name, **kwargs):
        seen.update(data=data, model=model_name)
        return {"summary": "Greets callers.", "answer": "greet() returns hello (L2).", "key_points": ["One function"]}

    monkeypatch.setattr("backend.api.workflow.ask_model", fake_model)
    monkeypatch.setattr("backend.services.model_service.validate_model", lambda name: name)
    result = client.post(
        f"/api/repositories/connections/{identifier}/explain",
        json={"path": "app/main.py", "commit": "a" * 40, "question": "What does greet return?", "model": "m:1"},
        headers=AUTH,
    )
    assert result.status_code == 200, result.text
    assert result.json()["answer"].startswith("greet()") and result.json()["source_truncated"] is False
    assert seen["model"] == "m:1" and seen["data"]["source"] == gh.source
    assert [name["name"] for name in seen["data"]["outline"]["symbols"]] == ["greet"]
    assert not any(method != "GET" for method, _, _ in gh.calls)
    blocked = client.post(
        f"/api/repositories/connections/{identifier}/explain",
        json={"path": ".env", "commit": "a" * 40, "model": "m:1"},
        headers=AUTH,
    )
    assert blocked.status_code == 422


def test_dead_code_scan_cannot_use_another_users_connection(client, repository, monkeypatch):
    identifier, _ = repository  # created by local-admin
    monkeypatch.setattr(
        settings(), "access_users_json", json.dumps({"alice": {"token": "alice-token", "role": "developer"}})
    )
    result = client.post(
        "/api/dead-code/scans",
        json={"mode": "github", "connection_id": identifier, "branch": "main"},
        headers={"Authorization": "Bearer alice-token"},
    )
    assert result.status_code == 404


def test_large_tree_listing_is_flagged_partial(client, repository, monkeypatch):
    identifier, gh = repository
    original = gh.request

    def many(method, path, **kwargs):
        if method == "GET" and path.startswith("git/trees/"):
            return {"tree": [{"path": f"f{i}.py", "type": "blob", "mode": "100644", "size": 1} for i in range(1600)]}
        return original(method, path, **kwargs)

    gh.request = many
    tree = client.get(f"/api/repositories/connections/{identifier}/tree", headers=AUTH).json()
    assert tree["truncated"] is True and tree["total_files"] == 1600 and len(tree["files"]) == 1500


def test_outline_shows_router_root_routes_as_slash(client, repository):
    identifier, gh = repository
    gh.source = '@router.post("")\ndef create():\n    return 1\n'
    outline = client.get(
        f"/api/repositories/connections/{identifier}/outline",
        params={"path": "app/main.py", "commit": "a" * 40},
        headers=AUTH,
    ).json()
    assert outline["symbols"][0]["endpoints"] == ["POST /"]
