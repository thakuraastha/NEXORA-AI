"""Version, approval and cross-page workflow invariants; models/GitHub explicitly mocked."""

import io
import zipfile
from contextlib import contextmanager
import pytest
from sqlalchemy.orm import sessionmaker
from backend.main import app
from backend.core.database import get_db
from backend.core.config import settings
from backend.models.tables import Project
from backend.services.project_context import retrieve_source, starter_files
from tests.staged_model import staged
from tests.generation_helpers import generate

AUTH = {"Authorization": "Bearer test-secret"}


@pytest.fixture
def artifact(client, monkeypatch):
    from backend.services.deadcode.scans import run_scan

    monkeypatch.setattr(
        "backend.api.deadcode.schedule",
        lambda sid, db: run_scan(sid, sessionmaker(bind=db.get_bind(), expire_on_commit=False)),
    )
    request = {
        "project_name": "workflow-app",
        "prompt": "Create a task management API",
        "template": "fastapi-tasks",
        "strategy": "starter",
    }
    plan = client.post("/api/generation-plans", json=request, headers={"Authorization": "Bearer test-secret"}).json()
    assert plan["proposed_additions"] == []
    request.update(plan_id=plan["plan_id"], scope_approved=True)
    response = generate(client, request)
    assert response.status_code == 201, response.text
    return response.json(), request


def test_plan_requires_explicit_unchanged_approval(client, artifact):
    output, request = artifact
    jobs = "/api/generation-jobs"
    assert client.post(jobs, json={**request, "prompt": "Changed app requirement"}, headers=AUTH).status_code == 409
    assert client.post(jobs, json={**request, "approved_additions": ["surprise-auth"]}, headers=AUTH).status_code == 409
    # The plan was consumed by the job that generated the artifact: reusing it is refused.
    reused = client.post(jobs, json=request, headers=AUTH)
    assert reused.status_code == 409 and "single-use" in reused.json()["detail"]
    assert client.post("/api/generation-jobs", json={**request, "scope_approved": False}, headers={"Authorization": "Bearer test-secret"}).status_code == 409
    assert output["scope"]["features"][0]["id"] == "requirement-1"


def test_source_auto_review_zip_and_exact_version(client, artifact):
    output, request = artifact
    pid = output["project_id"]
    review = client.get(f"/api/projects/{pid}/review", headers=AUTH).json()
    assert review["project"]["files"] == output["files"]
    assert review["reviews"] and review["checks"]
    scans = client.get("/api/dead-code/scans", headers=AUTH).json()
    assert any(scan["configuration"].get("project_id") == pid for scan in scans)
    response = client.get(f"/api/projects/{pid}/bundle", headers=AUTH)
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.read("workflow-app/app/main.py").decode() == output["files"]["app/main.py"]
        assert "workflow-app/tests/test_main.py" in archive.namelist()
    assert response.headers["X-Content-Hash"] == output["content_hash"]


def test_runtime_validation_result_is_counted_on_metrics(client, artifact, monkeypatch):
    from prometheus_client import REGISTRY

    output, request = artifact
    pid, version = output["project_id"], output["content_hash"]
    monkeypatch.setattr(
        "backend.services.artifact_validation.validate_runtime",
        lambda files: {"status": "failed", "executor": "kubernetes", "job_name": "validate-x", "job_uid": "u",
                       "pods": [], "detail": "test double"},
    )
    labels = {"result": "failed", "stage": "tests"}
    before = REGISTRY.get_sample_value("nexora_runtime_validation_total", labels) or 0
    assert client.post(f"/api/projects/{pid}/approve", json={"content_hash": version}, headers=AUTH).status_code == 200
    validated = client.post(f"/api/projects/{pid}/validate", json={"content_hash": version, "approved": True}, headers=AUTH)
    assert validated.json()["status"] == "failed"
    assert REGISTRY.get_sample_value("nexora_runtime_validation_total", labels) == before + 1
    assert 'nexora_runtime_validation_total{result="failed",stage="tests"}' in client.get("/metrics").text


def test_runtime_and_publication_require_exact_human_approval(client, artifact, monkeypatch):
    output, request = artifact
    pid, version = output["project_id"], output["content_hash"]
    endpoint = f"/api/projects/{pid}"
    monkeypatch.setattr(
        "backend.services.artifact_validation.validate_runtime",
        lambda files: {"status": "passed", "executor": "kubernetes", "detail": "test double"},
    )
    assert (
        client.post(endpoint + "/validate", json={"content_hash": version, "approved": True}, headers=AUTH).status_code
        == 409
    )
    assert (
        client.post(endpoint + "/publish", json={"content_hash": version, "branch": "review"}, headers=AUTH).status_code
        == 409
    )
    assert client.post(endpoint + "/approve", json={"content_hash": version}, headers=AUTH).status_code == 200
    assert (
        client.post(endpoint + "/validate", json={"content_hash": version, "approved": False}, headers=AUTH).status_code
        == 409
    )
    assert (
        client.post(endpoint + "/validate", json={"content_hash": version, "approved": True}, headers=AUTH).json()[
            "status"
        ]
        == "passed"
    )

    class Github:
        def publish(self, p, body):
            assert p.approved_hash == version
            return {"pull_request_url": "https://github.com/test/repo/pull/1"}

    monkeypatch.setattr("backend.services.github_connections.project_service", lambda db, project_id: Github())
    assert (
        client.post(endpoint + "/publish", json={"content_hash": version, "branch": "review"}, headers=AUTH).status_code
        == 201
    )
    with contextmanager(app.dependency_overrides[get_db])() as db:
        p = db.get(Project, pid)
        p.files = {**p.files, "README.md": "new version"}
        db.commit()
    assert (
        client.post(
            endpoint + "/publish", json={"content_hash": version, "branch": "review2"}, headers=AUTH
        ).status_code
        == 409
    )


def test_chat_retrieves_only_project_and_never_mutates(client, artifact, monkeypatch):
    output, request = artifact
    pid = output["project_id"]

    def answer(instruction, data, schema, **kwargs):
        assert data["content_hash"] == output["content_hash"]
        assert "read-only" in instruction
        return {
            "answer": "This route creates a task.",
            "reference_ids": [data["references"][0]["id"]],
            "uncertainty": "No runtime observations.",
        }

    monkeypatch.setattr("backend.api.workflow.complete_json", answer)
    result = client.post(
        f"/api/projects/{pid}/chat",
        json={"question": "How does create_item work?", "content_hash": output["content_hash"]},
     headers={"Authorization": "Bearer test-secret"})
    assert result.status_code == 200
    assert result.json()["read_only"] and result.json()["references"]
    assert client.get(f"/api/projects/{pid}", headers=AUTH).json()["files"] == output["files"]
    assert (
        client.post(f"/api/projects/{pid}/chat", json={"question": "Explain", "content_hash": "a" * 64}, headers={"Authorization": "Bearer test-secret"}).status_code
        == 409
    )
    monkeypatch.setattr(
        "backend.api.workflow.complete_json",
        lambda *a, **kw: {"answer": "Invented", "reference_ids": ["other-project.py:1"], "uncertainty": ""},
    )
    assert (
        client.post(
            f"/api/projects/{pid}/chat", json={"question": "Explain", "content_hash": output["content_hash"]}
        , headers={"Authorization": "Bearer test-secret"}).status_code
        == 422
    )


def test_generation_rejects_unapproved_route_and_missing_modules(monkeypatch):
    from backend.services.generator_service import generate, validate_generated_modules

    monkeypatch.setattr(settings(), "generation_mode", "llm")
    files = starter_files("fastapi-hello")
    monkeypatch.setattr(
        "backend.services.generator_service.complete_json",
        staged(lambda *a, **kw: {"files": {key: files[key] for key in ["app/main.py", "tests/test_main.py"]}}),
    )
    scope = {
        "features": [{"id": "requested", "description": "Need tasks", "routes": ["GET /tasks"]}],
        "limitations": [],
    }
    with pytest.raises(ValueError, match="approved scope"):
        generate("Create a task API unique scope", "fastapi-hello", scope=scope)
    with pytest.raises(ValueError, match="missing"):
        validate_generated_modules({"app/main.py": "from app.missing import route"})
    with pytest.raises(ValueError, match="execution primitive"):
        validate_generated_modules({"app/main.py": "eval('1')"})
    with pytest.raises(ValueError, match="dependency contract"):
        validate_generated_modules({"app/main.py": "import subprocess"})


def test_retrieval_is_bounded_and_cites_lines():
    result = retrieve_source(
        {"app/a.py": "def special_function():\n    return 4", "other.txt": "unrelated"}, "special_function", limit=1
    )
    assert result[0]["id"] == "app/a.py:1"
    assert len(result) == 1


def test_release_must_belong_to_current_project(client, artifact):
    from fastapi import HTTPException
    from backend.api.workflow import verify_project_release
    from types import SimpleNamespace

    output, _ = artifact
    project = SimpleNamespace(
        files=output["files"],
        approved_hash=output["content_hash"],
        repository_url="https://github.com/test/repo/pull/4",
    )
    import base64

    entries = [
        {"path": path, "type": "blob", "mode": "100644", "size": len(source.encode()), "sha": str(index)}
        for index, (path, source) in enumerate(project.files.items())
    ]
    blobs = {str(index): source for index, source in enumerate(project.files.values())}

    def request(method, path, **kwargs):
        if path.startswith("pulls/"):
            return {"merged": True, "merge_commit_sha": "a" * 40}
        if path.startswith("git/commits/"):
            return {"tree": {"sha": "tree"}}
        if path.startswith("git/trees/"):
            return {"tree": entries, "truncated": False}
        return {"encoding": "base64", "content": base64.b64encode(blobs[path.rsplit("/", 1)[1]].encode()).decode()}

    gh = SimpleNamespace(repo="test/repo", request=request)
    verify_project_release(gh, project, "a" * 40)
    with pytest.raises(HTTPException):
        verify_project_release(gh, project, "b" * 40)
    # Same PR and SHA cannot authorize remotely changed source, even if its
    # encoded length still matches the original metadata.
    blobs["0"] = "x" * len(blobs["0"])
    with pytest.raises(HTTPException) as changed:
        verify_project_release(gh, project, "a" * 40)
    assert changed.value.status_code == 409


def test_optional_additions_need_developer_opt_in(client, monkeypatch):
    monkeypatch.setattr("backend.services.model_service.validate_model", lambda name: name)
    monkeypatch.setattr(
        "backend.api.workflow.complete_json",
        lambda *a, **kw: {
            "requirements": [
                {
                    "id": "api/greet",
                    "description": "Requested greeting",
                    "routes": [{"method": "GET", "path": "/greet"}],
                }
            ],
            "proposed_additions": [
                {"id": "api/greet", "description": "Optional extra endpoint", "routes": ["GET /extra"]}
            ],
            "limitations": [],
        },
    )
    request = {
        "project_name": "optional-demo",
        "prompt": "Create a greeting API",
        "template": "fastapi-hello",
        "model": "test-model",
    }
    plan = client.post("/api/generation-plans", json=request, headers={"Authorization": "Bearer test-secret"})
    assert plan.status_code == 201
    plan = plan.json()
    from backend.api.workflow import approved_scope
    from backend.schemas.requests import GenerateRequest

    with contextmanager(app.dependency_overrides[get_db])() as db:
        body = GenerateRequest(**request, plan_id=plan["plan_id"], scope_approved=True)
        assert len(approved_scope(body, db)["features"]) == 1
        body.approved_additions = ["addition-1"]
        assert len(approved_scope(body, db)["features"]) == 2


def test_deadcode_approval_changes_only_exact_project_and_requires_revalidation(client, monkeypatch):
    from backend.services.deadcode.scans import run_scan
    from backend.services.deadcode.analyzer import digest

    monkeypatch.setattr(
        "backend.api.deadcode.schedule",
        lambda sid, db: run_scan(sid, sessionmaker(bind=db.get_bind(), expire_on_commit=False)),
    )
    pid = client.post("/api/projects", json={"project_name": "patch-demo"}, headers={"Authorization": "Bearer test-secret"}).json()["id"]
    with contextmanager(app.dependency_overrides[get_db])() as db:
        p = db.get(Project, pid)
        p.files = {"app/main.py": 'def _unused():\n    """Unused helper."""\n    return 4\n'}
        db.commit()
    project = client.get(f"/api/projects/{pid}", headers=AUTH).json()
    sid = client.post(
        "/api/dead-code/scans", json={"mode": "project", "project_id": pid, "public_api": False}, headers=AUTH
    ).json()["scan_id"]
    candidate = client.get(f"/api/dead-code/scans/{sid}/findings", headers=AUTH).json()[0]
    client.post(
        f"/api/dead-code/findings/{candidate['id']}/review",
        json={"status": "confirmed_unused", "reason": "All callers inspected"},
        headers=AUTH,
    )
    patch = client.post(
        f"/api/dead-code/scans/{sid}/patches", json={"finding_ids": [candidate["id"]]}, headers=AUTH
    ).json()
    endpoint = f"/api/dead-code/patches/{patch['id']}/apply"
    body = {"approved": True, "content_hash": project["content_hash"], "patch_hash": digest(patch["diff"])}
    assert client.post(endpoint, json={**body, "approved": False}, headers=AUTH).status_code == 409
    assert client.post(endpoint, json={**body, "patch_hash": "a" * 64}, headers=AUTH).status_code == 409
    response = client.post(endpoint, json=body, headers=AUTH)
    assert response.status_code == 200, response.text
    after = client.get(f"/api/projects/{pid}", headers=AUTH).json()
    assert "def _unused" not in after["files"]["app/main.py"]
    assert not after["approved_hash"] and not after["repository_url"]
    assert response.json()["github_changed"] is False
    assert client.post(endpoint, json=body, headers=AUTH).status_code == 409


def test_multi_file_generation_keeps_local_imports_connected(monkeypatch):
    from backend.services.generator_service import validate_generated_modules

    validate_generated_modules(
        {"app/main.py": "from .helpers import greeting", "app/helpers.py": 'def greeting():\n    return "hello"'}
    )
    with pytest.raises(ValueError, match="missing"):
        validate_generated_modules({"app/main.py": "from .helpers import greeting"})


def test_assistant_facts_distinguish_decorators_and_nested_bodies():
    from backend.services.project_context import explain_symbols

    facts = explain_symbols(
        {
            "app/main.py": '@app.get("/greet")\ndef greet():\n    def hidden():\n        dangerous()\n    return {"message": "hello"}\n'
        },
        "Explain greet",
    )
    assert "Handles GET /greet" in facts[0]
    assert "app.get" not in facts[0] and "dangerous" not in facts[0]
    assert "Returns: {'message': 'hello'}" in facts[0]


def test_scope_rejects_routes_without_explicit_method():
    from backend.api.workflow import ScopeFeature
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ScopeFeature(id="feature", description="Greeting", routes=["/salute"])
    assert ScopeFeature(id="feature", description="Greeting", routes=["GET /salute"]).routes == ["GET /salute"]


def test_direct_release_cannot_bypass_project_runtime_gate(client, artifact, monkeypatch):
    output, _ = artifact
    image = "ghcr.io/example/repo:" + "a" * 40

    def forbidden(*args, **kwargs):
        raise AssertionError("Release must stop before external calls or cluster mutation")

    monkeypatch.setattr("backend.api.deployments.GitHubService", forbidden)
    monkeypatch.setattr("backend.api.deployments.deploy", forbidden)
    assert client.post("/api/deployments/nexora-app/release", json={"image": image}, headers=AUTH).status_code == 409
    result = client.post(
        "/api/deployments/nexora-app/release", json={"image": image, "project_id": output["project_id"]}, headers=AUTH
    )
    assert result.status_code == 409
    assert "isolated tests" in result.json()["detail"]


def test_model_http_examples_use_objects_not_double_encoded_json():
    from backend.api.workflow import ModelHttpExample
    from pydantic import ValidationError

    example = ModelHttpExample(
        method="POST", path="/api/add", status=200, request_json={"a": 2, "b": 3}, expected_json={"result": 5}
    )
    assert example.request_json == {"a": 2, "b": 3}
    with pytest.raises(ValidationError):
        ModelHttpExample(method="POST", path="/api/add", status=200, request_json="a:2,b:3")


def test_developer_authored_scope_still_requires_exact_input_approval(client):
    request = {
        "project_name": "manual-calculator",
        "template": "fastapi-web",
        "model": "test-model",
        "prompt": "Build a browser calculator with an add API",
    }
    scope = {
        "requirements": [
            {
                "id": "human",
                "description": "Browser calculator and API",
                "routes": ["GET /", "GET /health", "POST /api/add"],
            }
        ],
        "proposed_additions": [],
        "limitations": [],
        "acceptance_checks": [
            {
                "method": "POST",
                "path": "/api/add",
                "status": 200,
                "request_json": {"a": 2, "b": 3},
                "expected_json": {"result": 5},
            }
        ],
    }
    result = client.post("/api/generation-plans/manual", json={"request": request, "scope": scope}, headers={"Authorization": "Bearer test-secret"})
    assert result.status_code == 201
    plan = result.json()
    assert plan["authoring"] == "developer" and plan["requirements"][0]["id"] == "requirement-1"
    assert client.post("/api/generation-jobs", json={**request, "plan_id": plan["plan_id"]}, headers={"Authorization": "Bearer test-secret"}).status_code == 409
    invalid = {**scope, "requirements": []}
    assert client.post("/api/generation-plans/manual", json={"request": request, "scope": invalid}, headers={"Authorization": "Bearer test-secret"}).status_code == 422
