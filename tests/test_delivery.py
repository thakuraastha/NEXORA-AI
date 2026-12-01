"""Local approval tests use isolated SQLite and fake GitHub/Kubernetes."""

import copy
import pytest
from fastapi import HTTPException
from backend.api import deployments, pipelines
from backend.services.delivery_service import candidate

SHA = "a" * 40
AUTH = {"Authorization": "Bearer test-secret"}


class FakeGitHub:
    repo = "test/repo"

    def __init__(self):
        self.delivery = {
            "id": 7,
            "sha": SHA,
            "task": "nexora-local-release",
            "environment": "minikube-local",
            "creator": {"login": "github-actions[bot]"},
            "payload": {
                "approval_mode": "local",
                "repository": self.repo,
                "sha": SHA,
                "ci_run_id": 10,
                "cd_run_id": 11,
            },
        }
        self.state = "pending"
        self.runs = {
            i: {
                "status": "completed",
                "conclusion": "success",
                "head_sha": SHA,
                "head_branch": "main",
                "path": path,
                "event": event,
                "head_repository": {"full_name": self.repo},
                "repository": {"full_name": self.repo},
            }
            for i, path, event in [
                (10, ".github/workflows/ci.yml", "push"),
                (11, ".github/workflows/deploy.yml", "workflow_run"),
            ]
        }
        self.reports = []
        self.sync_failure = False

    def request(self, method, path, **kwargs):
        if method == "POST":
            state = kwargs["json"]["state"]
            if self.sync_failure and state == "success":
                raise HTTPException(502, "GitHub unreachable")
            self.reports.append(state)
            self.state = state
            return {"state": state}
        if path == "deployments":
            return [copy.deepcopy(self.delivery)]
        if path == "deployments/7":
            return copy.deepcopy(self.delivery)
        if path == "deployments/7/statuses":
            return [{"state": self.state}]
        if path.startswith("actions/runs/"):
            return self.runs[int(path.split("/")[-1])]
        raise AssertionError(path)

    def verify_image(self, image):
        assert image == f"ghcr.io/{self.repo}:{SHA}"


STAGED_DIGEST = "sha256:" + "c" * 64


def stage(image):
    """Record a staging release of `image` that passed its post-deploy checks (the promotion rule)."""
    from backend.core.database import get_db
    from backend.main import app
    from backend.models.tables import Deployment

    db = next(app.dependency_overrides[get_db]())
    db.add(Deployment(namespace="nexora-staging", environment="staging", deployment_name="nexora-app",
                      image_reference=image, image_digest=STAGED_DIGEST, status="healthy"))
    db.commit()


@pytest.fixture
def delivery_env(client, monkeypatch):
    gh = FakeGitHub()
    stage(f"ghcr.io/{gh.repo}:{SHA}")
    monkeypatch.setattr("backend.services.preflight_service.preflight", lambda *a: {"passed": True, "checks": []})
    calls = []
    monkeypatch.setattr(deployments, "GitHubService", lambda: gh)
    monkeypatch.setattr(pipelines, "GitHubService", lambda: gh)
    monkeypatch.setattr(deployments, "KubernetesService", lambda **kwargs: object())

    def release(*args):
        assert args[5] == STAGED_DIGEST  # production verifies the digest staging recorded
        calls.append(args[2])
        return {"status": "healthy", "image": args[2], "deployment_id": 1}

    monkeypatch.setattr(deployments, "deploy", release)
    return gh, calls


def approve(client, **kwargs):
    return client.post("/api/deliveries/7/approve", headers=AUTH, json={"commit_sha": SHA, "approved": True, **kwargs})


def test_local_approval_release_and_duplicate_rejection(client, delivery_env):
    gh, calls = delivery_env
    assert client.get("/api/deliveries").json()[0]["state"] == "pending"
    result = approve(client)
    assert result.status_code == 200
    assert result.json()["status"] == "healthy"
    assert gh.reports == ["in_progress", "success"]
    assert approve(client).status_code == 409
    assert len(calls) == 1
    assert client.get("/api/deliveries").json()[0]["local_status"] == "healthy"


@pytest.mark.parametrize("body", [{"approved": False}, {"approved": "true"}, {"commit_sha": "b" * 40}])
def test_reject_missing_or_stale_approval(client, delivery_env, body):
    assert approve(client, **body).status_code in (409, 422)
    assert delivery_env[1] == []


def test_token_required(client, delivery_env):
    assert client.post("/api/deliveries/7/approve", json={"commit_sha": SHA, "approved": True}).status_code == 401
    assert delivery_env[1] == []


@pytest.mark.parametrize(
    "run_id,field,value",
    [
        (10, "event", "pull_request"),
        (10, "head_branch", "review"),
        (10, "conclusion", "failure"),
        (10, "path", ".github/workflows/untrusted.yml"),
        (10, "head_repository", {"full_name": "attacker/repo"}),
        (11, "status", "in_progress"),
        (11, "head_sha", "b" * 40),
        (11, "repository", {"full_name": "attacker/repo"}),
    ],
)
def test_reject_untrusted_workflow(client, delivery_env, run_id, field, value):
    gh, calls = delivery_env
    gh.runs[run_id][field] = value
    assert approve(client).status_code == 409
    assert calls == []


@pytest.mark.parametrize(
    "field,value",
    [("task", "deploy"), ("environment", "production"), ("creator", {"login": "someone"}), ("payload", "bad")],
)
def test_invalid_delivery_provenance(field, value):
    gh = FakeGitHub()
    gh.delivery[field] = value
    with pytest.raises(HTTPException):
        candidate(gh, gh.delivery)


def test_already_started_request_is_rejected(client, delivery_env):
    gh, calls = delivery_env
    gh.state = "in_progress"
    assert approve(client).status_code == 409
    assert calls == []


def test_failed_release_reports_failure_with_recovery(client, delivery_env, monkeypatch):
    gh, _ = delivery_env
    monkeypatch.setattr(
        deployments, "deploy", lambda *args: {"status": "deployment_failed", "recovery": {"status": "recovered"}}
    )
    result = approve(client)
    assert result.status_code == 502
    assert result.json()["detail"]["recovery"]["status"] == "recovered"
    assert gh.reports == ["in_progress", "failure"]
    assert approve(client).status_code == 409


def test_github_reporting_failure_does_not_repeat_release(client, delivery_env):
    gh, calls = delivery_env
    gh.sync_failure = True
    result = approve(client)
    assert result.status_code == 200
    assert result.json()["github_status_synced"] is False
    assert approve(client).status_code == 409
    assert len(calls) == 1


def test_operation_error_is_durable(client, delivery_env, monkeypatch):
    gh, calls = delivery_env

    def fail(*args):
        raise HTTPException(503, "Cluster unavailable")

    monkeypatch.setattr(deployments, "deploy", fail)
    assert approve(client).status_code == 503
    assert gh.reports == ["in_progress", "error"]
    assert approve(client).status_code == 409
    assert client.get("/api/deliveries").json()[0]["local_status"] == "operation_error"


def test_failed_preflight_never_starts_release(client, delivery_env, monkeypatch):
    gh, calls = delivery_env
    monkeypatch.setattr(
        "backend.services.preflight_service.preflight",
        lambda *a: {"passed": False, "checks": [{"check": "permissions", "passed": False}]},
    )
    assert approve(client).status_code == 409
    assert calls == []
    assert gh.reports == []
    assert client.get("/api/deliveries").json()[0]["local_status"] is None


def test_reconcile_repairs_reporting_without_redeploy(client, delivery_env, monkeypatch):
    from types import SimpleNamespace
    from tests.test_rollback import BASE

    gh, calls = delivery_env
    assert approve(client).status_code == 200
    data = copy.deepcopy(BASE)
    data["spec"]["template"]["spec"]["containers"][0]["image"] = "ghcr.io/test/repo:" + SHA
    monkeypatch.setattr(deployments, "KubernetesService", lambda **kwargs: SimpleNamespace(raw=lambda name: data))
    response = client.post("/api/deliveries/7/reconcile", headers=AUTH)
    assert response.status_code == 200
    assert response.json()["reconciled"]
    assert len(calls) == 1
    data["status"]["readyReplicas"] = 0
    assert client.post("/api/deliveries/7/reconcile", headers=AUTH).status_code == 409
    assert len(calls) == 1


def test_delivery_without_staging_pass_is_refused_before_any_release(client, delivery_env):
    from sqlalchemy import delete
    from backend.core.database import get_db
    from backend.main import app
    from backend.models.tables import Deployment

    gh, calls = delivery_env
    db = next(app.dependency_overrides[get_db]())
    db.execute(delete(Deployment))
    db.commit()
    result = approve(client)
    assert result.status_code == 409 and "staging" in result.json()["detail"]
    assert calls == [] and gh.reports == []
    assert client.get("/api/deliveries").json()[0]["local_status"] is None


def test_preflight_registry_check_uses_the_real_github_service_credential(monkeypatch):
    """Live 2 Dec: preflight read gh.client.headers, which GitHubService does not have, so registry_access always
    failed with AttributeError and every release was refused. Exercise it with the real class."""
    import httpx

    from backend.services.github_service import GitHubService
    from backend.services.preflight_service import preflight

    seen = {}

    class Response:
        def __init__(self, payload=None):
            self.payload = payload or {}

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    class Transport:
        def __init__(self, timeout):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url, params, auth):
            seen["auth"], seen["scope"] = auth, params["scope"]
            return Response({"token": "registry-token"})

        def head(self, url, headers):
            seen["manifest"], seen["bearer"] = url, headers["Authorization"]
            return Response()

    monkeypatch.setattr(httpx, "Client", Transport)

    class Kube:
        api_client = None
        namespace = "nexora"

        def raw(self, name):
            return {}

    gh = GitHubService(repository="thakuraastha/NEXORA-AI", token="ghp_platformtoken")
    monkeypatch.setattr(gh, "verify_image", lambda image: None)
    image = "ghcr.io/thakuraastha/nexora-ai:" + "f" * 40
    checks = {c["check"]: c for c in preflight(gh, Kube(), "nexora-app", image)["checks"]}
    assert checks["registry_access"]["passed"] is True, checks["registry_access"]
    assert seen["auth"] == ("nexora", "ghp_platformtoken") and seen["scope"] == "repository:thakuraastha/nexora-ai:pull"
    assert seen["manifest"].endswith("/v2/thakuraastha/nexora-ai/manifests/" + "f" * 40)
    assert seen["bearer"] == "Bearer registry-token"
