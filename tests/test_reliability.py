"""Isolated regressions for durable jobs, access policy, telemetry and partial metrics."""

import asyncio
from contextlib import contextmanager
import httpx
import pytest
from sqlalchemy import select
from backend.main import app
from backend.core.database import get_db
from backend.core.config import settings
from backend.models.tables import GenerationJob, Project
from backend.api.generator import generation
from backend.schemas.requests import GenerateRequest

BODY = {"project_name": "durable-demo", "prompt": "Create a simple hello API", "template": "fastapi-hello"}
AUTH = {"Authorization": "Bearer test-secret"}


def approved(client, headers=AUTH):
    """BODY with a fresh approved starter plan: every job needs one, and a plan serves exactly one job."""
    from tests.generation_helpers import plan

    return plan(client, BODY, headers)


@pytest.fixture(autouse=True)
def queue_without_model_inference(monkeypatch):
    # Queue durability/roles tests exercise deterministic starters, not scope planning.
    monkeypatch.setattr(settings(), "generation_mode", "template")


def test_queued_job_survives_poll_and_cancel(client):
    response = client.post("/api/generation-jobs", json=approved(client), headers={"Authorization": "Bearer test-secret"})
    assert response.status_code == 202
    job = response.json()["job_id"]
    assert client.get("/api/generation-jobs/" + job, headers=AUTH).json()["status"] == "queued"
    assert client.post("/api/generation-jobs/" + job + "/cancel", headers={"Authorization": "Bearer test-secret"}).json()["status"] == "cancelled"
    assert client.post("/api/generation-jobs/" + job + "/cancel", headers={"Authorization": "Bearer test-secret"}).json()["status"] == "cancelled"
    assert client.get("/api/projects", headers=AUTH).json() == []


def test_generation_result_and_job_receipt_commit_together(client, monkeypatch):
    monkeypatch.setattr(settings(), "generation_mode", "template")
    body = approved(client)
    job = client.post("/api/generation-jobs", json=body, headers={"Authorization": "Bearer test-secret"}).json()["job_id"]
    with contextmanager(app.dependency_overrides[get_db])() as db:
        from backend.services import transitions

        transitions.change(db, db.get(GenerationJob, job), "running", actor="system:generation-worker")
        db.commit()
        result = generation(GenerateRequest(**body), db, job_id=job)
        assert db.get(GenerationJob, job).result_json["project_id"] == result["project_id"]
        assert db.get(GenerationJob, job).status == "awaiting_approval"
    assert client.post("/api/generation-jobs/" + job + "/cancel", headers={"Authorization": "Bearer test-secret"}).json()["status"] == "awaiting_approval"


def test_cancelled_result_cannot_create_project(client, monkeypatch):
    monkeypatch.setattr(settings(), "generation_mode", "template")
    body = approved(client)
    job = client.post("/api/generation-jobs", json=body, headers={"Authorization": "Bearer test-secret"}).json()["job_id"]
    client.post("/api/generation-jobs/" + job + "/cancel", headers={"Authorization": "Bearer test-secret"})
    with contextmanager(app.dependency_overrides[get_db])() as db:
        with pytest.raises(Exception) as error:
            generation(GenerateRequest(**body), db, job_id=job)
        assert error.value.status_code == 409
        assert list(db.scalars(select(Project))) == []


def test_queue_admission_is_bounded(client):
    for _ in range(5):
        assert client.post("/api/generation-jobs", json=approved(client), headers={"Authorization": "Bearer test-secret"}).status_code == 202
    assert client.post("/api/generation-jobs", json=approved(client), headers={"Authorization": "Bearer test-secret"}).status_code == 429


def test_named_roles_enforce_reads_and_operator_controls(client, monkeypatch):
    import json

    monkeypatch.setattr(
        settings(),
        "access_users_json",
        json.dumps(
            {
                "alice": {"token": "viewer-token", "role": "viewer"},
                "bob": {"token": "developer-token", "role": "developer"},
                "ops": {"token": "operator-token", "role": "operator"},
            }
        ),
    )
    assert client.get("/api/projects").status_code == 401
    assert client.get("/api/projects", headers={"Authorization": "Bearer viewer-token"}).status_code == 200
    assert (
        client.post("/api/generation-jobs", json=approved(client), headers={"Authorization": "Bearer viewer-token"}).status_code
        == 403
    )
    assert (
        client.post("/api/generation-jobs", json=approved(client), headers={"Authorization": "Bearer developer-token"}).status_code
        == 202
    )
    assert client.get("/api/backups", headers={"Authorization": "Bearer developer-token"}).status_code == 403
    assert client.get("/api/backups", headers={"Authorization": "Bearer operator-token"}).status_code == 200


def test_request_correlation_and_bounded_route_labels(client):
    identifier = "a" * 32
    response = client.get("/api/projects/999999", headers={"traceparent": f"00-{identifier}-" + ("b" * 16) + "-01"})
    assert response.headers["X-Request-ID"] != identifier
    assert len(response.headers["X-Request-ID"]) == 32
    metrics = client.get("/metrics").text
    assert "nexora_api_duration_seconds" in metrics
    assert 'route="/api/projects/{project_id}"' in metrics
    assert 'route="/api/projects/999999"' not in metrics


def test_monitoring_batch_is_one_request_and_keeps_missing_series(monkeypatch):
    from backend.api import monitoring

    calls = []
    original = httpx.AsyncClient

    def request(req):
        calls.append(req)
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {"result": [{"metric": {"nexora_metric": "cpu_cores"}, "value": [1, "0.2"]}]},
            },
        )

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(request), **kwargs)
    )
    result = asyncio.run(monitoring.collect(project_id=14))
    query = calls[0].url.params["query"]
    assert 'deployment="project-14-preview"' in query
    assert 'service="project-14-preview"' in query
    assert 'pod=~"project-14-preview-.+"' in query
    assert len(calls) == 1
    assert result["metrics"]["cpu_cores"][0]["value"][1] == "0.2"
    assert result["metrics"]["memory_bytes"] == []


def test_failed_batch_falls_back_and_reports_only_failed_metric(monkeypatch):
    from backend.api import monitoring

    original = httpx.AsyncClient

    def request(req):
        query = req.url.params["query"]
        if "label_replace" in query or "container_memory_working_set_bytes" in query:
            return httpx.Response(503)
        return httpx.Response(200, json={"status": "success", "data": {"result": []}})

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(request), **kwargs)
    )
    result = asyncio.run(monitoring.collect())
    assert result["status"] == "partial"
    assert list(result["failures"]) == ["memory_bytes"]


def test_backup_restorable_and_operator_only(client, monkeypatch, tmp_path):
    import sqlite3
    import hashlib
    from backend.api import operations

    path = tmp_path / "source.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("create table evidence (value text)")
        db.execute("insert into evidence values ('preserved')")
    monkeypatch.setattr(settings(), "database_url", "sqlite:///" + str(path))
    monkeypatch.setattr(operations, "DIRECTORY", tmp_path / "backups")
    assert client.post("/api/backups").status_code == 401
    response = client.post("/api/backups", headers=AUTH)
    assert response.status_code == 201
    item = response.json()
    content = client.get("/api/backups/" + item["id"] + "/download", headers=AUTH).content
    assert hashlib.sha256(content).hexdigest() == item["sha256"]
    with sqlite3.connect(tmp_path / "backups" / (item["id"] + ".sqlite")) as db:
        assert db.execute("select value from evidence").fetchone()[0] == "preserved"


def test_service_smoke_reads_raw_json_and_explicit_named_port():
    from types import SimpleNamespace
    from backend.services.kubernetes_service import KubernetesService

    calls = []

    def proxy(*args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(status=200, data=b'{"status":"ok"}')

    kube = object.__new__(KubernetesService)
    kube.namespace = "nexora"
    kube.core = SimpleNamespace(connect_get_namespaced_service_proxy_with_path=proxy)
    assert kube.smoke("nexora-app")["status"] == "ok"
    assert calls[0][0][0] == "nexora-app:http"
    assert calls[0][1]["_preload_content"] is False


def test_unpublished_journey_does_not_invent_ci(client):
    project = client.post("/api/projects", json={"project_name": "journey-demo"}, headers={"Authorization": "Bearer test-secret"}).json()
    response = client.get(f"/api/projects/{project['id']}/journey", headers=AUTH)
    assert response.status_code == 200
    assert response.json()["ci"].startswith("not started · publish a GitHub pull request")
    assert response.json()["review"] == "review required"
