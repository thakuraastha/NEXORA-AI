def test_projects(client):
    assert client.get("/health").json()["status"] == "ok"
    result = client.post("/api/projects", json={"project_name": "task-manager"}, headers={"Authorization": "Bearer test-secret"})
    assert result.status_code == 201
    pid = result.json()["id"]
    auth = {"Authorization": "Bearer test-secret"}
    assert client.get(f"/api/projects/{pid}", headers=auth).json()["name"] == "task-manager"
    assert len(client.get("/api/projects", headers=auth).json()) == 1
    assert client.get("/api/projects/999", headers=auth).status_code == 404
    # Anonymous callers see no workspace data.
    assert client.get("/api/projects").json() == []
    assert client.get(f"/api/projects/{pid}").status_code == 404
    assert client.post("/api/projects", json={"project_name": "../escape"}, headers={"Authorization": "Bearer test-secret"}).status_code == 422
    assert client.post(f"/api/projects/{pid}/approve", json={"content_hash": "x"}).status_code == 401


def test_generate_approve_hash_and_errors(client, monkeypatch):
    from backend.core.config import settings

    monkeypatch.setattr(settings(), "generation_mode", "template")
    result = client.post(
        "/api/generate",
        json={"project_name": "generated-api", "prompt": "Create a task API", "template": "fastapi-tasks"},
     headers={"Authorization": "Bearer test-secret"})
    assert result.status_code == 201
    generated = result.json()
    assert generated["generation_mode"] == "template"
    project_id = generated["project_id"]
    auth = {"Authorization": "Bearer test-secret"}
    endpoint = f"/api/projects/{project_id}/approve"
    assert client.post(endpoint, json={"content_hash": "stale"}, headers=auth).status_code == 409
    assert client.post(endpoint, json={"content_hash": generated["content_hash"]}, headers=auth).json()["approved"]
    assert client.post("/api/analyze", json={"source": "def broken("}, headers={"Authorization": "Bearer test-secret"}).json()["valid"] is False
    monkeypatch.setattr(settings(), "github_token", "")
    monkeypatch.setattr(settings(), "github_auth_mode", "token")
    assert client.get("/api/pipelines").status_code == 503
    assert (
        client.post(
            "/api/generate", json={"project_name": "new-app", "prompt": "Create an API", "template": "unknown"}
        , headers={"Authorization": "Bearer test-secret"}).status_code
        == 422
    )


def test_fix_approval_stages_and_clears_review(client, monkeypatch):
    from backend.core.config import settings

    monkeypatch.setattr(settings(), "generation_mode", "template")
    generated = client.post(
        "/api/generate", json={"project_name": "fix-project", "prompt": "Create a hello API"}
    , headers={"Authorization": "Bearer test-secret"}).json()
    pid = generated["project_id"]
    path = "README.md"
    before = generated["files"][path]
    from backend.core.security import content_hash

    proposal = {
        "file_path": path,
        "before": before,
        "after": "# Reviewed fix\n",
        "diff": "example",
        "explanation": "Document fix",
        "verification": ["CI"],
        "content_hash": content_hash({path: "# Reviewed fix\n"}),
    }
    diagnosis = {"summary": "Missing docs", "evidence": [], "references": []}
    monkeypatch.setattr("backend.api.diagnostics.diagnose", lambda log, past_incidents=(): diagnosis)
    monkeypatch.setattr("backend.api.diagnostics.suggest", lambda *a: proposal)
    response = client.post(
        "/api/fixes/suggest",
        json={"log": "Missing documentation", "project_id": pid, "file_path": path, "before": before},
     headers={"Authorization": "Bearer test-secret"})
    assert response.status_code == 200
    did = response.json()["diagnosis_id"]
    auth = {"Authorization": "Bearer test-secret"}
    endpoint = f"/api/fixes/{did}/apply"
    assert client.post(endpoint, json={"content_hash": "stale"}, headers=auth).status_code == 409
    assert client.post(endpoint, json={"content_hash": proposal["content_hash"]}, headers=auth).status_code == 200
    current = client.get(f"/api/projects/{pid}", headers=auth).json()
    assert current["files"][path] == "# Reviewed fix\n"
    assert current["approved_hash"] == ""
    assert client.post(endpoint, json={"content_hash": proposal["content_hash"]}, headers=auth).status_code == 409


def test_project_edit_delete_authorization(client):
    project = client.post("/api/projects", json={"project_name": "editable-project"}, headers={"Authorization": "Bearer test-secret"}).json()
    endpoint = f"/api/projects/{project['id']}"
    assert client.patch(endpoint, json={"description": "updated"}).status_code == 401
    auth = {"Authorization": "Bearer test-secret"}
    assert client.patch(endpoint, json={"description": "updated"}, headers=auth).json()["description"] == "updated"
    assert client.delete(endpoint, headers=auth).status_code == 204
    assert client.get(endpoint, headers=auth).status_code == 404
