"""Model catalog and per-request routing; no model download or live generation."""

import httpx
import pytest
from backend.core.config import settings, ROOT
from backend.services import model_service
from tests.staged_model import staged


def response(payload, code=200):
    return httpx.Response(code, json=payload, request=httpx.Request("GET", "http://ollama.test"))


def test_catalog_filters_embeddings_and_remote_models(monkeypatch):
    monkeypatch.setattr(
        httpx,
        "get",
        lambda *a, **k: response(
            {"models": [{"name": "coder:latest", "size": 123}, {"name": "embed:latest"}, {"name": "cloud:latest"}]}
        ),
    )
    payload = {
        "coder:latest": {"capabilities": ["completion"]},
        "embed:latest": {"capabilities": ["embedding"]},
        "cloud:latest": {"capabilities": ["completion"], "remote_host": "https://ollama.com"},
    }
    monkeypatch.setattr(httpx, "post", lambda *a, **k: response(payload[k["json"]["model"]]))
    result = model_service.installed_models()
    assert result["connected"]
    assert [m["name"] for m in result["models"]] == ["coder:latest"]


def test_catalog_unavailable_has_actionable_state(monkeypatch):
    def unavailable(*a, **k):
        raise httpx.ConnectError("Offline")

    monkeypatch.setattr(httpx, "get", unavailable)
    result = model_service.installed_models()
    assert result["connected"] is False
    assert result["models"] == []


@pytest.mark.parametrize("name,connected,status", [("missing:latest", True, 422), ("coder:latest", False, 503)])
def test_unknown_or_unavailable_model_cannot_generate(client, monkeypatch, name, connected, status):
    monkeypatch.setattr(
        model_service,
        "installed_models",
        lambda: {"connected": connected, "models": [{"name": "coder:latest"}], "message": "Start Ollama"},
    )
    result = client.post(
        "/api/generate",
        json={"project_name": "model-test", "prompt": "Create a task API", "template": "fastapi-tasks", "model": name},
     headers={"Authorization": "Bearer test-secret"})
    assert result.status_code == status
    assert client.get("/api/projects").json() == []


def test_model_choice_reaches_llm_without_changing_default(client, monkeypatch):
    monkeypatch.setattr(settings(), "generation_mode", "llm")
    original = settings().ollama_model
    monkeypatch.setattr(
        model_service,
        "installed_models",
        lambda: {"connected": True, "models": [{"name": "coder:latest"}], "message": "Connected"},
    )
    calls = []

    def complete(instruction, data, schema, **kwargs):
        calls.append(kwargs["model_name"])
        return {
            "files": {
                name: (ROOT / "templates/fastapi-tasks" / name).read_text()
                for name in ["app/main.py", "tests/test_main.py"]
            }
        }

    monkeypatch.setattr("backend.services.generator_service.complete_json", staged(complete))
    from backend.services.project_context import routes, starter_files

    monkeypatch.setattr(
        "backend.api.workflow.complete_json",
        lambda *a, **kw: {
            "requirements": [
                {"id": "tasks", "description": "Task API", "routes": routes(starter_files("fastapi-tasks"))}
            ],
            "proposed_additions": [],
            "limitations": [],
        },
    )
    request = {
        "project_name": "model-test",
        "prompt": "Create a task API",
        "template": "fastapi-tasks",
        "model": "coder:latest",
    }
    plan = client.post("/api/generation-plans", json=request, headers={"Authorization": "Bearer test-secret"}).json()
    result = client.post(
        "/api/generate",
        json={**request, "plan_id": plan["plan_id"], "scope_approved": True},
     headers={"Authorization": "Bearer test-secret"})
    assert result.status_code == 201
    assert result.json()["model_used"] == "coder:latest"
    assert result.json()["provider"] == "ollama"
    assert calls and set(calls) == {"coder:latest"}  # one staged call per file, all on the chosen model
    assert settings().ollama_model == original


def test_model_name_cannot_be_an_arbitrary_endpoint(client):
    result = client.post(
        "/api/generate",
        json={
            "project_name": "model-test",
            "prompt": "Create a task API",
            "model": "http://attacker.invalid/?secret=true",
        },
     headers={"Authorization": "Bearer test-secret"})
    assert result.status_code == 422
