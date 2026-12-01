"""Regression tests for the remediation pass (auth coverage, leases, pipeline sync, RAG, dashboards)."""

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from kubernetes.client.exceptions import ApiException

from backend.main import app

ROOT = Path(__file__).resolve().parents[1]


def test_every_write_operation_requires_workspace_authentication(client):
    checked = []
    for path, operations in app.openapi()["paths"].items():
        for method in operations:
            if method.upper() in {"GET", "HEAD", "OPTIONS"}:
                continue
            response = client.request(method.upper(), re.sub(r"\{[^}]+\}", "1", path), json={})
            checked.append((response.status_code, method, path))
    assert len(checked) > 30
    # The Alertmanager webhook has its own detection-only credential: refused with 401, or with 503
    # while that credential is unconfigured. No unauthenticated write ever succeeds.
    webhooks = {"/api/healing/alerts", "/api/alerts"}
    webhook = [row for row in checked if row[2] in webhooks]
    assert len(webhook) == 2 and all(row[0] in {401, 503} for row in webhook)
    # Self-registration is the one intentional anonymous write; an empty body is rejected by validation.
    registration = {"/api/auth/register"}
    register = [row for row in checked if row[2] in registration]
    assert register == [(422, "post", "/api/auth/register")]
    allowed = webhooks | registration
    assert [row for row in checked if row[0] != 401 and row[2] not in allowed] == []


class FakeCoordination:
    def __init__(self, existing=None):
        self.existing = existing
        self.created, self.deleted = [], []

    def create_namespaced_lease(self, namespace, body, **kwargs):
        if self.existing is not None:
            raise ApiException(status=409)
        spec = body["spec"]
        stamp = datetime.fromisoformat(spec["renewTime"].replace("Z", "+00:00"))
        self.existing = lease(spec["holderIdentity"], stamp, spec["leaseDurationSeconds"], uid=f"uid-{len(self.created)}")
        self.created.append(body)
        return self.existing

    def read_namespaced_lease(self, name, namespace, **kwargs):
        return self.existing

    def delete_namespaced_lease(self, name, namespace, body=None, **kwargs):
        if self.existing is None:
            raise ApiException(status=404)
        if body["preconditions"]["uid"] != self.existing.metadata.uid:
            raise ApiException(status=409)
        self.deleted.append(body["preconditions"])
        self.existing = None


def lease(holder, renewed, duration, uid="stale"):
    return SimpleNamespace(
        spec=SimpleNamespace(
            holder_identity=holder, renew_time=renewed, acquire_time=renewed, lease_duration_seconds=duration
        ),
        metadata=SimpleNamespace(uid=uid, resource_version="7", creation_timestamp=renewed),
    )


def kube(tmp_path, coordination):
    from backend.services.kubernetes_service import KubernetesService

    service = object.__new__(KubernetesService)
    service.namespace, service.coordination, service.operation_root = "nexora", coordination, tmp_path
    service.rollout_timeout = 120
    return service


def test_lease_records_duration_and_is_released(tmp_path):
    coordination = FakeCoordination()
    service = kube(tmp_path, coordination)
    service.acquire("nexora-app")
    spec = coordination.created[0]["spec"]
    assert spec["leaseDurationSeconds"] >= 600 and spec["acquireTime"] and spec["renewTime"]
    service.release()
    assert coordination.existing is None


def test_live_lease_blocks_and_expired_lease_is_taken_over(tmp_path):
    now = datetime.now(timezone.utc)
    coordination = FakeCoordination(lease("other:nexora-app", now, 600))
    with pytest.raises(HTTPException) as busy:
        kube(tmp_path, coordination).acquire("nexora-app")
    assert busy.value.status_code == 409 and coordination.deleted == []

    coordination.existing = lease("crashed:nexora-app", now - timedelta(hours=2), 600)
    service = kube(tmp_path, coordination)
    service.acquire("nexora-app")
    assert coordination.deleted == [{"uid": "stale", "resourceVersion": "7"}]
    assert coordination.existing.spec.holder_identity.endswith(":nexora-app")
    service.release()


def test_legacy_lease_without_duration_expires_and_release_never_deletes_a_new_owner(tmp_path):
    old = datetime.now(timezone.utc) - timedelta(days=1)
    coordination = FakeCoordination(lease("legacy:nexora-app", old, None))
    service = kube(tmp_path, coordination)
    service.acquire("nexora-app")
    # Simulate this operation outliving its lease and another controller taking over.
    coordination.existing = lease("newer:nexora-app", datetime.now(timezone.utc), 600, uid="newer")
    service.release()
    assert coordination.existing.metadata.uid == "newer"


class FakeRuns:
    repo = "owner/repo"

    def __init__(self, runs):
        self._runs = runs

    def runs(self):
        return self._runs

    def normalize(self, run):
        return {
            "run_id": run["id"],
            "commit_sha": run["head_sha"],
            "image_reference": None,
            "conclusion": run.get("conclusion"),
            "status": run["status"],
        }


RUN = {
    "id": 42,
    "head_sha": "a" * 40,
    "status": "completed",
    "conclusion": "success",
    "created_at": "2026-11-28T10:00:00Z",
    "updated_at": "2026-11-28T10:05:00Z",
}


def test_pipeline_listing_is_read_only_and_sync_is_idempotent(client, monkeypatch):
    from backend.api import pipelines
    from backend.core.database import get_db
    from backend.models.tables import PipelineRun
    from sqlalchemy import func, select

    monkeypatch.setattr(pipelines, "GitHubService", lambda: FakeRuns([RUN]))
    auth = {"Authorization": "Bearer test-secret"}

    def count():
        with next(app.dependency_overrides[get_db]()) as db:
            return db.scalar(select(func.count()).select_from(PipelineRun))

    assert client.get("/api/pipelines").status_code == 200
    assert count() == 0
    assert client.post("/api/pipelines/sync").status_code == 401
    assert client.post("/api/pipelines/sync", headers=auth).json() == {"created": 1, "updated": 0}
    assert client.post("/api/pipelines/sync", headers=auth).json() == {"created": 0, "updated": 1}
    assert count() == 1


def test_pipeline_sync_recovers_from_a_concurrent_insert(client, monkeypatch):
    from backend.api import pipelines
    from backend.core.database import get_db
    from backend.models.tables import PipelineRun
    from sqlalchemy.orm import Session

    monkeypatch.setattr(pipelines, "GitHubService", lambda: FakeRuns([RUN]))
    original = Session.commit
    raced = {"done": False}

    def racing_commit(self):
        # Race the sync's own insert, not unrelated commits made earlier in the request (e.g. principal lookup).
        if not raced["done"] and any(isinstance(item, PipelineRun) for item in self.new):
            raced["done"] = True
            self.rollback()
            # A concurrent request records the same GitHub run first.
            with next(app.dependency_overrides[get_db]()) as other:
                other.add(PipelineRun(github_run_id="42", status="in_progress"))
                original(other)
            self.add(PipelineRun(github_run_id="42", status="success"))
        return original(self)

    monkeypatch.setattr(Session, "commit", racing_commit)
    response = client.post("/api/pipelines/sync", headers={"Authorization": "Bearer test-secret"})
    assert response.status_code == 200, response.text
    with next(app.dependency_overrides[get_db]()) as db:
        rows = db.query(PipelineRun).filter_by(github_run_id="42").all()
    assert len(rows) == 1 and rows[0].status == "success"


def test_dispatch_targets_the_projects_bound_repository_default_branch(client, monkeypatch):
    from backend.api import pipelines
    from backend.services import github_connections

    calls = []

    class Bound:
        def request(self, method, path, **kwargs):
            calls.append((method, path, kwargs.get("json")))
            return {"default_branch": "trunk"} if method == "GET" else {}

    monkeypatch.setattr(github_connections, "project_service", lambda db, project_id: Bound())
    monkeypatch.setattr(pipelines, "GitHubService", lambda: pytest.fail("global repository must not be used"))
    auth = {"Authorization": "Bearer test-secret"}
    project = client.post("/api/projects", json={"project_name": "bound-app"}, headers=auth).json()
    response = client.post("/api/pipelines/trigger", json={"project_id": project["id"]}, headers=auth)
    assert response.status_code == 202, response.text
    assert ("POST", "actions/workflows/ci.yml/dispatches", {"ref": "trunk"}) in calls


def test_retrieval_query_keeps_traceback_and_kubernetes_signals_first():
    from backend.services.rag_service import retrieval_query

    noise = [f"INFO step {i} ok" for i in range(200)]
    log = "\n".join(
        noise[:50]
        + ["Traceback (most recent call last):", '  File "app/main.py", line 3', "ModuleNotFoundError: No module named 'x'"]
        + noise[50:120]
        + ["Warning: Back-off pulling image ghcr.io/x:latest", "pod/x ImagePullBackOff", "context deadline exceeded (Timeout)"]
        + noise[120:]
    )
    query = retrieval_query(log)
    assert len(query) <= 1000
    for needle in ["ModuleNotFoundError", "ImagePullBackOff", "Timeout", 'File "app/main.py"']:
        assert needle in query
    assert query.index("ModuleNotFoundError") < query.index("INFO step 199")
    assert len(query.splitlines()) == len(set(query.splitlines()))


def test_collection_identity_separates_embedding_models(monkeypatch):
    from backend.core.config import settings
    from rag import retriever

    monkeypatch.setattr(settings(), "embedding_model", "sentence-transformers/all-MiniLM-L6-v2")
    assert retriever.collection_name() == "nexora_runbooks"
    monkeypatch.setattr(settings(), "embedding_model", "BAAI/bge-small-en-v1.5")
    other = retriever.collection_name()
    assert other.startswith("nexora_runbooks_") and other != "nexora_runbooks"


def test_grafana_configmap_is_generated_from_the_authoritative_dashboard():
    from scripts.render_dashboard import render

    expected = render()
    assert (ROOT / "kubernetes/monitoring/dashboard.yaml").read_text() == expected
    import yaml

    embedded = yaml.safe_load(expected)["data"]["nexora.json"]
    assert json.loads(embedded) == json.loads((ROOT / "monitoring/grafana/dashboards/nexora.json").read_text())


def test_example_environment_contains_no_credentials():
    values = dict(
        line.split("=", 1) for line in (ROOT / ".env.example").read_text().splitlines() if "=" in line and not line.startswith("#")
    )
    for key in ["GITHUB_TOKEN", "ADMIN_TOKEN", "GITHUB_REPOSITORY"]:
        assert values.get(key, "") == "", key
    assert not re.search(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_", (ROOT / ".env.example").read_text())


def test_thinking_capability_failure_is_not_cached(monkeypatch):
    import httpx
    from backend.services import llm_service

    llm_service._profiles.clear()
    responses = iter([httpx.ConnectError("down"), {"capabilities": ["completion", "thinking"]}])

    def fake_post(url, json, timeout):
        item = next(responses)
        if isinstance(item, Exception):
            raise item
        return httpx.Response(200, json=item, request=httpx.Request("POST", url))

    monkeypatch.setattr(llm_service.httpx, "post", fake_post)
    assert llm_service.supports_thinking("http://ollama:11434", "qwen3:test") is False
    assert llm_service.supports_thinking("http://ollama:11434", "qwen3:test") is True
    assert llm_service.supports_thinking("http://ollama:11434", "qwen3:test") is True


FAKE_KUBECTL = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["KUBECTL_LOG"], "a") as log:
    log.write(json.dumps(args) + "\n")
if "create" in args:
    sys.stdin.read()
    print(json.dumps({"metadata": {"uid": "mine"}}))
elif args[-4:-2] == ["lease", "nexora-operation-lock"] or ("lease" in args and "get" in args):
    print(json.dumps({"metadata": {"uid": os.environ["LEASE_UID"]}}))
elif "get" in args and "deployment" in args:
    print(json.dumps({
        "metadata": {"generation": 1},
        "spec": {"replicas": 1, "template": {"spec": {"containers": [{"name": "app", "image": "old"}]}}},
        "status": {"observedGeneration": 1, "replicas": 1, "updatedReplicas": 1, "readyReplicas": 1, "availableReplicas": 1},
    }))
'''


@pytest.mark.parametrize("lease_uid,deleted", [("mine", True), ("someone-else", False)])
def test_standalone_release_only_releases_its_own_lease(tmp_path, lease_uid, deleted):
    import os
    import subprocess
    import sys

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "kubectl"
    fake.write_text(FAKE_KUBECTL.replace("#!/usr/bin/env python3", "#!" + sys.executable))
    fake.chmod(0o755)
    config = tmp_path / "kubeconfig"
    config.write_text("{}")
    log = tmp_path / "calls.log"
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "KUBECTL_LOG": str(log), "LEASE_UID": lease_uid}
    image = "ghcr.io/owner/app:" + "a" * 40
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/release.py"), "nexora-app", image, "--kubeconfig", str(config)],
        env=env, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert all(call[0] == "--kubeconfig=" + str(config) for call in calls)
    lease_body = next(call for call in calls if "create" in call)
    assert lease_body
    assert any("delete" in call for call in calls) is deleted


def test_standalone_release_refuses_a_missing_kubeconfig(tmp_path):
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/release.py"), "nexora-app", "ghcr.io/o/a:" + "a" * 40, "--kubeconfig", str(tmp_path / "none")],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 2 and "current context is never used" in result.stderr


@pytest.mark.parametrize("value", ['{"dev": {"role": "root", "token": "SUPERSECRET"}}', "{bad SUPERSECRET", "[]"])
def test_malformed_access_users_fail_startup_without_echoing_tokens(value):
    from pydantic import ValidationError
    from backend.core.config import Settings

    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None, access_users_json=value)
    assert "SUPERSECRET" not in str(error.value)
    assert "ACCESS_USERS_JSON" in str(error.value) or "workspace user" in str(error.value)


def test_context_window_follows_model_metadata_and_memory_budget():
    from backend.services.llm_service import context_window

    gqa = {"context_length": 32768, "kv_bytes_per_token": 2 * 28 * 4 * 128 * 2}  # qwen2.5-coder:7b
    full_attention = {"context_length": 16384, "kv_bytes_per_token": 2 * 32 * 32 * 128 * 2}  # codellama 7B
    assert context_window(gqa, configured=16384, kv_budget_mb=2048) == 16384
    assert context_window(full_attention, configured=16384, kv_budget_mb=2048) == 4096
    assert context_window({"context_length": 8192}, configured=16384, kv_budget_mb=2048) == 8192
    assert context_window(None, configured=16384, kv_budget_mb=2048) == 16384


def test_profile_reads_ollama_show_metadata(monkeypatch):
    import httpx
    from backend.services import llm_service

    llm_service._profiles.clear()
    body = {
        "capabilities": ["completion"],
        "model_info": {
            "llama.attention.head_count": 32,
            "llama.attention.head_count_kv": 32,
            "llama.block_count": 32,
            "llama.context_length": 16384,
            "llama.embedding_length": 4096,
        },
    }
    monkeypatch.setattr(
        llm_service.httpx,
        "post",
        lambda url, json, timeout: httpx.Response(200, json=body, request=httpx.Request("POST", url)),
    )
    profile = llm_service.model_profile("http://ollama:11434", "codellama:latest")
    assert profile == {"thinking": False, "context_length": 16384, "kv_bytes_per_token": 524288}


def test_runtime_runner_cleanup_cannot_fail_a_passed_validation():
    import ast
    from backend.services import artifact_validation

    runner = next(
        value
        for value in vars(artifact_validation).values()
        if isinstance(value, str) and "server.terminate()" in value
    )
    tree = ast.parse(runner)
    final = next(node for node in ast.walk(tree) if isinstance(node, ast.Try) and node.finalbody)
    guarded = [node for node in final.finalbody if isinstance(node, ast.Try)]
    caught = {ast.unparse(handler.type) for node in guarded for handler in node.handlers}
    assert guarded and "PermissionError" in next(iter(caught))


def test_published_project_cannot_be_renamed(client):
    from backend.core.database import get_db
    from backend.models.tables import Project

    auth = {"Authorization": "Bearer test-secret"}
    created = client.post("/api/projects", json={"project_name": "published-app"}, headers=auth).json()
    assert client.patch(f"/api/projects/{created['id']}", json={"description": "draft edit"}, headers=auth).status_code == 200
    with next(app.dependency_overrides[get_db]()) as db:
        db.get(Project, created["id"]).repository_url = "https://github.com/owner/published-app"
        db.commit()
    response = client.patch(f"/api/projects/{created['id']}", json={"project_name": "renamed-app"}, headers=auth)
    assert response.status_code == 409


def test_dead_code_findings_carry_a_review_class_and_entry_points_are_never_findings():
    from backend.services.deadcode.analyzer import analyze_sources

    source = (
        "from fastapi import FastAPI\napp = FastAPI()\n\n@app.get('/x')\ndef route():\n    return 1\n\n"
        "def _unused():\n    return 2\n"
    )
    result = analyze_sources({"app.py": source}, public_api=False)
    names = {f["symbol"]["name"]: f for f in result["findings"]}
    assert "route" not in names and "app.py::route" in result["entry_points"]
    assert names["_unused"]["classification"] in {"confirmed_unused_candidate", "potentially_unused"}
    dynamic = analyze_sources({"app.py": source + "\ngetattr(__import__('app'), '_unused')\n"}, public_api=False)
    flagged = {f["symbol"]["name"]: f for f in dynamic["findings"]}
    assert flagged.get("_unused", {}).get("classification", "dynamic_or_uncertain") == "dynamic_or_uncertain"


def test_python_platform_images_install_cpu_only_torch():
    pinned = re.search(r"^torch==([\w.]+)(?:\s|$)", (ROOT / "requirements.lock").read_text(), re.M).group(1)
    cpu = (ROOT / "requirements-torch-cpu.lock").read_text()
    assert re.search(r"^torch==" + re.escape(pinned) + r"\s", cpu, re.M)
    assert "--hash=sha256:" in cpu
    for recipe in ["Dockerfile", "kubernetes/platform/Containerfile"]:
        text = (ROOT / recipe).read_text()
        assert "--no-deps --require-hashes -r requirements-torch-cpu.lock --index-url https://download.pytorch.org/whl/cpu" in text, recipe
        assert text.index("download.pytorch.org/whl/cpu") < text.index("-r requirements.lock"), recipe


def test_schema_grammar_rejection_falls_back_to_json_mode_once(monkeypatch):
    import sys
    from types import SimpleNamespace
    from langchain_core.prompts import ChatPromptTemplate
    from backend.services import llm_service

    formats, instructions = [], []

    class Model:
        def __init__(self, **kwargs):
            formats.append(kwargs["format"])

    class Pipeline:
        def __init__(self, prompt, model):
            self.prompt = prompt

        def invoke(self, data):
            if formats[-1] != "json":
                raise RuntimeError('{"error":{"code":400,"message":"Failed to initialize samplers: failed to parse grammar"}}')
            instructions.append(self.prompt)
            return SimpleNamespace(content='{"ok": true}', response_metadata={"done_reason": "stop"})

    class Prompt:
        def __init__(self, text):
            self.text = text

        def __or__(self, model):
            return Pipeline(self.text, model)

    monkeypatch.setattr(ChatPromptTemplate, "from_messages", lambda messages: Prompt(messages[0].content))
    monkeypatch.setattr(llm_service, "model_profile", lambda *a: {"thinking": False})
    monkeypatch.setitem(sys.modules, "langchain_ollama", SimpleNamespace(ChatOllama=Model))
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    assert llm_service.complete_json("Plan", {"x": 1}, schema) == {"ok": True}
    assert formats == [schema, "json"]
    assert '"required": ["ok"]' in instructions[0]


def test_other_model_errors_are_not_retried(monkeypatch):
    import sys
    from types import SimpleNamespace
    from langchain_core.prompts import ChatPromptTemplate
    from backend.services import llm_service

    calls = []

    class Pipeline:
        def invoke(self, data):
            calls.append(1)
            raise RuntimeError("connection refused")

    monkeypatch.setattr(ChatPromptTemplate, "from_messages", lambda messages: type("P", (), {"__or__": lambda self, m: Pipeline()})())
    monkeypatch.setattr(llm_service, "model_profile", lambda *a: None)
    monkeypatch.setitem(sys.modules, "langchain_ollama", SimpleNamespace(ChatOllama=lambda **kw: object()))
    with pytest.raises(RuntimeError, match="connection refused"):
        llm_service.complete_json("Plan", {}, {"type": "object"})
    assert calls == [1]


def test_model_plan_with_list_body_keeps_the_check_without_an_unverifiable_body(client, monkeypatch):
    monkeypatch.setattr("backend.services.model_service.validate_model", lambda name: name)
    monkeypatch.setattr(
        "backend.api.workflow.complete_json",
        lambda *a, **kw: {
            "requirements": [{"id": "x", "description": "List tasks", "routes": [{"method": "GET", "path": "/tasks"}]}],
            "proposed_additions": [],
            "limitations": [],
            "acceptance_checks": [
                {"method": "GET", "path": "/tasks", "status": 200, "request_json": None, "expected_json": [{"id": 1}]},
                {"method": "GET", "path": "/health", "status": 200, "expected_json": {"status": "ok"}},
            ],
        },
    )
    request = {"project_name": "list-demo", "prompt": "List my tasks please", "template": "fastapi-tasks", "model": "test-model"}
    response = client.post("/api/generation-plans", json=request, headers={"Authorization": "Bearer test-secret"})
    assert response.status_code == 201, response.text
    checks = {c["path"]: c for c in response.json()["acceptance_checks"]}
    assert checks["/tasks"]["status"] == 200 and checks["/tasks"]["expected_json"] is None
    assert checks["/health"]["expected_json"] == {"status": "ok"}


def test_generation_worker_lock_is_per_database(monkeypatch, tmp_path):
    from sqlalchemy import create_engine
    from backend.core import database
    from backend.services import job_service

    monkeypatch.setattr(database, "engine", create_engine(f"sqlite:///{tmp_path}/one.db"))
    first = job_service.worker_lock_path()
    monkeypatch.setattr(database, "engine", create_engine(f"sqlite:///{tmp_path}/two.db"))
    second = job_service.worker_lock_path()
    assert first == tmp_path / "one.db.worker.lock" and second == tmp_path / "two.db.worker.lock"


@pytest.mark.parametrize(
    "error,expected",
    [
        (RuntimeError("prediction aborted, token repeat limit reached (status code: -1)"), "stuck repeating"),
        (TimeoutError("timed out"), "OLLAMA_TIMEOUT_SECONDS"),
        (ConnectionError("connection refused"), "Start local models"),
        (KeyError("files"), "Generation failed (KeyError)"),
        (__import__("fastapi").HTTPException(422, "Generated routes do not match the approved scope; AI service unavailable"), "Generated routes do not match"),
        (RuntimeError("upstream unavailable"), "Generation failed (RuntimeError)"),
        (ValueError("token=ghp_" + "a" * 36 + " invalid"), "[REDACTED]"),
    ],
)
def test_failed_generation_jobs_explain_the_cause(error, expected):
    from backend.services.job_service import failure_message

    message = failure_message(error)
    assert expected in message and "ghp_" not in message


def test_looping_model_is_reported_as_a_model_outcome_not_an_outage(client, monkeypatch):
    from backend.api import generator

    def looping(*args, **kwargs):
        raise RuntimeError("prediction aborted, token repeat limit reached (status code: -1)")

    monkeypatch.setattr(generator, "generate", looping)
    from backend.core.config import settings

    monkeypatch.setattr(settings(), "generation_mode", "template")
    response = client.post(
        "/api/generate",
        json={"project_name": "loop-demo", "prompt": "A task API with create and list", "template": "fastapi-tasks"},
        headers={"Authorization": "Bearer test-secret"},
    )
    assert response.status_code == 422 and "stuck repeating" in response.json()["detail"]


def test_validation_pods_opt_into_a_localhost_apparmor_profile(monkeypatch):
    from backend.core.config import settings
    from backend.services.artifact_validation import job_spec

    def pod_security():
        return job_spec("validate-x", "localhost/runner@sha256:" + "a" * 64, [], "b" * 64)["spec"]["template"]["spec"]["securityContext"]

    monkeypatch.setattr(settings(), "validation_apparmor_profile", "")
    assert "appArmorProfile" not in pod_security()
    monkeypatch.setattr(settings(), "validation_apparmor_profile", "nexora-workload")
    assert pod_security()["appArmorProfile"] == {"type": "Localhost", "localhostProfile": "nexora-workload"}
    assert pod_security()["runAsNonRoot"] is True


def test_apparmor_profile_keeps_container_protections_and_allows_stacked_peers():
    text = (ROOT / "kubernetes/platform/apparmor/nexora-workload").read_text()
    for rule in ["deny mount,", "deny /sys/kernel/security/** rwklx,", "deny @{PROC}/kcore rwklx,", "signal (send,receive) peer=nexora-workload//&unconfined,"]:
        assert rule in text
    import yaml

    docs = list(yaml.safe_load_all((ROOT / "kubernetes/platform/ollama.yaml").read_text()))
    pod = next(d for d in docs if d and d["kind"] == "Deployment")["spec"]["template"]["spec"]
    assert pod["securityContext"]["appArmorProfile"] == {"type": "Localhost", "localhostProfile": "nexora-workload"}



def test_looping_model_is_retried_once_with_light_sampling(monkeypatch):
    import sys
    from types import SimpleNamespace
    from langchain_core.prompts import ChatPromptTemplate
    from backend.services import llm_service

    builds = []

    class Model:
        def __init__(self, **kwargs):
            builds.append(kwargs)

    class Pipeline:
        def invoke(self, data):
            if builds[-1]["temperature"] == 0:
                raise RuntimeError("prediction aborted, token repeat limit reached (status code: -1)")
            return SimpleNamespace(content='{"ok": true}', response_metadata={"done_reason": "stop"})

    monkeypatch.setattr(ChatPromptTemplate, "from_messages", lambda m: type("P", (), {"__or__": lambda self, model: Pipeline()})())
    monkeypatch.setattr(llm_service, "model_profile", lambda *a: None)
    monkeypatch.setitem(sys.modules, "langchain_ollama", SimpleNamespace(ChatOllama=Model))
    assert llm_service.complete_json("Build", {"x": 1}, {"type": "object"}) == {"ok": True}
    assert [b["temperature"] for b in builds] == [0, 0.3]
    assert builds[0]["repeat_penalty"] is None and builds[1]["repeat_penalty"] == 1.1



def test_syntax_feedback_names_the_line_and_code():
    from backend.services.generator_service import validate_files

    source = "from fastapi import Path\n\ndef update(item_id: int = Path(...), item: dict):\n    return item\n"
    with pytest.raises(ValueError) as error:
        validate_files({"app/main.py": source})
    message = str(error.value)
    assert "app/main.py line 3" in message and "Offending code: def update(" in message


def test_generation_repairs_use_recovery_sampling(monkeypatch):
    from backend.core.config import settings
    from backend.services import generator_service

    monkeypatch.setattr(settings(), "generation_mode", "llm")
    generator_service._cache.clear()
    seen = []

    def model(instruction, data, *args, **kwargs):
        seen.append((data.get("validation_feedback") is not None, kwargs.get("recovery")))
        return {"files": {"app/main.py": "def broken(:\n    pass\n", "tests/test_main.py": "def test_x():\n    assert True\n"}}

    monkeypatch.setattr(generator_service, "complete_json", lambda i, d, *a, **kw: {"source": model(i, d, *a, **kw)["files"].get(d["target_path"], "")})
    with pytest.raises(ValueError):
        generator_service.generate("A greeting API please", "fastapi-hello")
    # Only the very first request is deterministic; every retry or repair uses recovery sampling.
    assert seen[0] == (False, False) and len(seen) == 6 and all(item == (True, True) for item in seen[1:])


def test_fix_reuses_the_diagnosis_of_the_same_log_only(client, monkeypatch):
    from backend.api import diagnostics

    diagnoses = []

    def fake_diagnose(log, past_incidents=()):
        diagnoses.append(log)
        return {"summary": "missing module", "redacted_log": log, "references": [], "possible_causes": [], "evidence": []}

    monkeypatch.setattr(diagnostics, "diagnose", fake_diagnose)
    monkeypatch.setattr(diagnostics, "suggest", lambda log, path, before, result: {"after": before, "explanation": result["summary"], "verification": ["x"], "diff": "", "content_hash": "h"})
    auth = {"Authorization": "Bearer test-secret"}
    first = client.post("/api/diagnose", json={"log": "ModuleNotFoundError: x"}, headers=auth).json()
    body = {"log": "ModuleNotFoundError: x", "file_path": "app/main.py", "before": "pass\n", "diagnosis_id": first["diagnosis_id"]}
    assert client.post("/api/fixes/suggest", json=body, headers=auth).status_code == 200
    assert len(diagnoses) == 1
    client.post("/api/fixes/suggest", json={**body, "log": "A different failure log"}, headers=auth)
    assert len(diagnoses) == 2



def test_retrieval_warm_up_never_raises(monkeypatch):
    import sys
    from types import SimpleNamespace
    from backend.services import rag_service

    calls = []
    monkeypatch.setitem(sys.modules, "rag.retriever", SimpleNamespace(store=lambda: SimpleNamespace(similarity_search=lambda q, k: calls.append(q))))
    rag_service.warm_retrieval()
    assert calls
    monkeypatch.setitem(sys.modules, "rag.retriever", SimpleNamespace(store=lambda: (_ for _ in ()).throw(OSError("no index"))))
    rag_service.warm_retrieval()


def test_static_analysis_errors_trigger_a_repair(monkeypatch):
    from backend.core.config import settings
    from backend.services import generator_service
    from backend.services.project_context import starter_files

    monkeypatch.setattr(settings(), "generation_mode", "llm")
    generator_service._cache.clear()
    good = starter_files("fastapi-hello")
    # An undefined helper (not a well-known import, which is added automatically) needs a repair.
    broken_main = good["app/main.py"] + "\n\ndef empty_response():\n    return build_reply(status_code=204)\n"
    feedbacks = []

    def model(instruction, data, *args, **kwargs):
        feedbacks.append(data["validation_feedback"])
        main = broken_main if len([f for f in feedbacks if f is None]) <= 2 and not any(feedbacks) else good["app/main.py"]
        return {"source": main if data["target_path"] == "app/main.py" else good[data["target_path"]]}

    monkeypatch.setattr(generator_service, "complete_json", model)
    result = generator_service.generate("A greeting API please", "fastapi-hello")
    assert result["timing"]["admission_attempts"] == 2
    assert any(f and "Undefined name `build_reply`" in f for f in feedbacks)
    assert all(report["valid"] for report in result["validation"].values())


def test_framework_misuse_is_caught_statically():
    from backend.services.generator_service import validate_framework_usage

    with pytest.raises(ValueError, match="Response\\(status_code=204\\)"):
        validate_framework_usage({"app/main.py": "from fastapi.responses import JSONResponse\ndef f():\n    return JSONResponse(status_code=204)\n"})
    validate_framework_usage({"app/main.py": "def f():\n    return JSONResponse(content={}, status_code=200)\n"})


def test_platform_writes_tests_from_the_approved_contract(monkeypatch):
    import ast
    from backend.core.config import settings
    from backend.services import generator_service
    from backend.services.project_context import starter_files, routes

    monkeypatch.setattr(settings(), "generation_mode", "llm")
    generator_service._cache.clear()
    base = starter_files("fastapi-web")
    asked = []

    def model(instruction, data, *args, **kwargs):
        asked.append(data["target_path"])
        if data["target_path"] == "web/assets/app.js":
            assert set(data["already_generated"]) == {"app/main.py", "web/index.html"}
        if data["target_path"] == "web/index.html":
            assert data["stylesheet"] == base["web/assets/style.css"]
        return {"source": base[data["target_path"]]}

    monkeypatch.setattr(generator_service, "complete_json", model)
    checks = [{"method": "POST", "path": "/api/greet", "status": 200, "request_json": {"name": "a"}, "expected_json": {"message": "Hello, a!"}}]
    scope = {"features": [{"id": "g", "description": "Greet", "routes": routes(base)}], "limitations": [], "acceptance_checks": checks}
    result = generator_service.generate("A browser greeting page please", "fastapi-web", scope=scope)
    # The model writes application files in dependency order and is never asked for tests.
    assert asked == ["app/main.py", "web/index.html", "web/assets/app.js"]
    tests = result["files"]["tests/test_main.py"]
    ast.parse(tests)
    assert "Written by NEXORA" in tests and "/api/greet" in tests and "test_page_and_assets_are_connected" in tests
    assert result["files"]["web/assets/style.css"] == base["web/assets/style.css"]



def test_generated_javascript_is_syntax_checked_without_running_it():
    import shutil
    from backend.services.generator_service import validate_files

    if not shutil.which("node"):
        pytest.skip("node is not installed here; the isolated runner checks JavaScript instead")
    validate_files({"web/assets/app.js": "const items = [];\nexport function add(x) { items.push(x); }\n"})
    with pytest.raises(ValueError, match="web/assets/app.js: JavaScript syntax error"):
        validate_files({"web/assets/app.js": "list.innerHTML = \\\\`<li>x</li>`;\n"})


def test_route_mismatch_names_the_routes_and_ignores_parameter_names(monkeypatch):
    from backend.core.config import settings
    from backend.services import generator_service
    from backend.services.project_context import starter_files, routes

    monkeypatch.setattr(settings(), "generation_mode", "llm")
    base = starter_files("fastapi-tasks")
    renamed = base["app/main.py"].replace("{item_id}", "{task_id}").replace("item_id:", "task_id:").replace("item_id", "task_id")
    monkeypatch.setattr(generator_service, "complete_json", lambda i, d, *a, **k: {"source": renamed if d["target_path"] == "app/main.py" else base[d["target_path"]]})
    scope = {"features": [{"id": "t", "description": "Tasks", "routes": routes(base)}], "limitations": []}
    generator_service._cache.clear()
    generator_service.generate("A task API please", "fastapi-tasks", scope=scope)  # {task_id} == {item_id}
    scope["features"][0]["routes"] = routes(base) + ["GET /tasks/{item_id}/history"]
    generator_service._cache.clear()
    with pytest.raises(ValueError, match="missing: GET /tasks/\\{item_id\\}/history; unexpected: none"):
        generator_service.generate("A task API please", "fastapi-tasks", scope=scope)


def test_static_contract_check_compares_app_with_approved_examples():
    from backend.services.generator_service import validate_acceptance_contract

    app = (
        "from fastapi import FastAPI, Query\nfrom pydantic import BaseModel\napp = FastAPI()\n"
        "class Item(BaseModel):\n    name: str\n    qty: int = 1\n    note: str | None\n"
        "@app.post('/api/items')\ndef add(item: Item):\n    return {'id': 1, 'name': item.name, 'bought': False}\n"
        "@app.put('/api/items/{item_id}/bought')\ndef buy(item_id: int):\n    return {'id': item_id, 'bought': True}\n"
    )
    good = {"acceptance_checks": [
        {"method": "POST", "path": "/api/items", "status": 200, "request_json": {"name": "Milk"}, "expected_json": {"id": 1, "bought": False}},
        {"method": "PUT", "path": "/api/items/1/bought", "status": 200, "expected_json": {"bought": True}},
    ]}
    validate_acceptance_contract({"app/main.py": app}, good)
    bad = {"acceptance_checks": [{"method": "POST", "path": "/api/items", "status": 200, "request_json": {"title": "x"}, "expected_json": {"done": False}}]}
    with pytest.raises(ValueError) as error:
        validate_acceptance_contract({"app/main.py": app}, bad)
    message = str(error.value)
    assert "requires ['name']" in message and "lacks approved request fields ['title']" in message and "['done']" in message
    with pytest.raises(ValueError, match="default twice"):
        validate_acceptance_contract({"app/main.py": "from fastapi import Query\ndef f(q: str = Query(None, default='x')):\n    return q\n"}, None)


def test_unrepaired_contract_violation_is_returned_as_a_blocking_finding(monkeypatch):
    from backend.core.config import settings
    from backend.services import generator_service
    from backend.services.project_context import starter_files

    monkeypatch.setattr(settings(), "generation_mode", "llm")
    generator_service._cache.clear()
    base = starter_files("fastapi-hello")
    broken = base["app/main.py"] + "\n\ndef empty():\n    return JSONResponse(status_code=204)\n"
    calls = []

    def model(instruction, data, *args, **kwargs):
        calls.append(data.get("validation_feedback"))
        return {"source": broken}

    monkeypatch.setattr(generator_service, "complete_json", model)
    result = generator_service.generate("A greeting API please", "fastapi-hello")
    assert len(calls) == 3 and calls[1] and "JSONResponse needs content" in calls[1]
    findings = result["validation"]["app/main.py"]["issues"]
    assert any(i["category"] == "contract" and i["severity"] == "error" for i in findings)
    assert result["validation"]["app/main.py"]["valid"] is False


def test_escaped_backticks_are_repaired_only_when_the_result_parses():
    import shutil

    import pytest

    from backend.services.generator_service import validate_files

    if not shutil.which("node"):
        pytest.skip("node is not installed")
    files = validate_files({"web/assets/app.js": "const label = \\`Notes: \\` + 3;\n"})
    assert files["web/assets/app.js"] == "const label = `Notes: ` + 3;\n"
    with pytest.raises(ValueError, match="JavaScript syntax error"):
        validate_files({"web/assets/app.js": "list.innerHTML += \\<div>Loading</div>\\n;\n"})


def test_json_fields_taken_as_query_parameters_break_the_contract():
    import pytest

    from backend.services.generator_service import validate_acceptance_contract

    scope = {
        "acceptance_checks": [
            {"method": "POST", "path": "/api/notes", "status": 200, "request_json": {"title": "a", "text": "b"}}
        ]
    }
    query = 'from fastapi import FastAPI\napp = FastAPI()\n@app.post("/api/notes")\ndef add(title: str, text: str):\n    return {}\n'
    with pytest.raises(ValueError, match=r"does not read the JSON request body \(it takes \['text', 'title'\]"):
        validate_acceptance_contract({"app/main.py": query}, scope)
    model = (
        "from fastapi import FastAPI\nfrom pydantic import BaseModel\napp = FastAPI()\n"
        "class Note(BaseModel):\n    title: str\n    text: str\n"
        '@app.post("/api/notes")\ndef add(note: Note):\n    return {}\n'
    )
    validate_acceptance_contract({"app/main.py": model}, scope)


def test_route_mismatch_names_the_approved_route_spelling(monkeypatch):
    import pytest

    from backend.services import generator_service

    main = (
        "from fastapi import FastAPI\nfrom fastapi.responses import FileResponse\n"
        "from prometheus_client import make_asgi_app\napp = FastAPI()\n"
        'app.mount("/metrics", make_asgi_app())\n'
        '@app.get("/")\ndef root():\n    return {}\n'
        '@app.get("/health")\ndef health():\n    return {"status": "ok"}\n'
        '@app.get("/tasks")\ndef tasks():\n    return []\n'
    )
    scope = {"features": [{"routes": ["GET /tasks", "GET /tasks/{task_id}"]}], "limitations": [], "acceptance_checks": []}
    monkeypatch.setattr(generator_service, "complete_json", lambda *a, **k: {"source": main})
    monkeypatch.setattr(generator_service.settings(), "generation_mode", "llm")
    with pytest.raises(ValueError, match=r"missing: GET /tasks/\{task_id\}; unexpected: none"):
        generator_service._generate_once("A task API", "fastapi-tasks", "m", scope)


def test_contract_repair_adds_only_missing_routes_and_applies_small_edits(monkeypatch):
    from backend.services import generator_service

    head = (
        "from fastapi import FastAPI, HTTPException\nfrom pydantic import BaseModel\napp = FastAPI()\n"
        "tasks = {}\n"
        "class TaskIn(BaseModel):\n    id: int\n    title: str\n"
        '@app.get("/health")\ndef health():\n    return {"status": "ok"}\n'
        '@app.post("/tasks", status_code=201)\ndef create(task: TaskIn):\n'
        '    tasks[len(tasks) + 1] = task.title\n    return {"id": len(tasks), "title": task.title}\n'
    )
    scope = {"acceptance_checks": [{"method": "POST", "path": "/tasks", "status": 201,
                                    "request_json": {"title": "a"}, "expected_json": {"title": "a"}}]}
    required = ["GET /health", "POST /tasks", "GET /tasks/{task_id}"]
    route = (
        '@app.get("/tasks/{task_id}")\ndef get_task(task_id: int):\n    if task_id not in tasks:\n'
        '        raise HTTPException(404)\n    return {"id": task_id, "title": tasks[task_id]}'
    )
    replies = [
        {"source": route},
        {"edits": [{"find": "    id: int\n", "replace": ""}], "explanation": "Drop id", "verification": ["POST"]},
    ]
    monkeypatch.setattr(generator_service, "complete_json", lambda *a, **k: replies.pop(0))
    repaired = generator_service.repair_contract(head, scope, required)
    assert '@app.get("/tasks/{task_id}")' in repaired and "    id: int\n" not in repaired
    assert generator_service._gap_count(generator_service.contract_gaps(repaired, scope, required)) == 0


def test_contract_repair_keeps_the_original_when_no_change_helps(monkeypatch):
    from backend.services import generator_service

    source = 'from fastapi import FastAPI\napp = FastAPI()\n@app.get("/health")\ndef health():\n    return {}\n'
    monkeypatch.setattr(generator_service, "complete_json", lambda *a, **k: {"source": "x = 1"})
    assert generator_service.repair_contract(source, {}, ["GET /health", "GET /tasks"]) == source


def test_missing_well_known_imports_are_added_deterministically():
    from backend.services.generator_service import add_missing_imports

    source = (
        '"""Notes."""\nfrom fastapi import FastAPI\napp = FastAPI()\n'
        '@app.delete("/notes/{note_id}")\ndef delete(note_id: int = Path(..., gt=0)):\n'
        "    return Response(status_code=204)\n"
    )
    fixed = add_missing_imports(source)
    assert fixed.startswith('"""Notes."""\nfrom fastapi import Path\nfrom fastapi import Response\n') or (
        "from fastapi import Response" in fixed and "from fastapi import Path" in fixed
    )
    compile(fixed, "app/main.py", "exec")
    # pathlib.Path usage is ambiguous and left alone; a complete module is unchanged.
    pathlib_use = "from fastapi import FastAPI\nBASE = Path(__file__).parent\n"
    assert add_missing_imports(pathlib_use) == pathlib_use
    assert add_missing_imports(fixed) == fixed


def test_route_parameter_order_is_fixed_and_checked_by_compiling():
    from backend.services.generator_service import fix_parameter_order

    source = (
        "from fastapi import FastAPI, Path, Query\nfrom typing import Annotated\nfrom pydantic import BaseModel\n"
        "app = FastAPI()\nclass Item(BaseModel):\n    title: str\n"
        '@app.put("/tasks/{item_id}")\ndef update(item_id: int = Path(..., ge=1), item: Item):\n    return {}\n'
    )
    fixed = fix_parameter_order(source)
    assert "def update(item: Item, item_id: int = Path(..., ge=1)):" in fixed
    compile(fixed, "app/main.py", "exec")
    annotated = "def f(q: Annotated[int, Query(default=1)], limit: int = 10):\n    return q\n"
    assert fix_parameter_order(annotated) == annotated


def test_setting_an_undeclared_field_on_a_request_model_is_flagged():
    import pytest

    from backend.services.generator_service import validate_acceptance_contract

    source = (
        "from fastapi import FastAPI\nfrom pydantic import BaseModel\napp = FastAPI()\nnotes = []\n"
        "class Note(BaseModel):\n    title: str\n"
        '@app.post("/api/notes")\ndef add(note: Note):\n    note.id = len(notes) + 1\n    notes.append(note)\n    return note\n'
    )
    with pytest.raises(ValueError, match=r"add sets note.id, but model Note has no field id"):
        validate_acceptance_contract({"app/main.py": source}, {})
    fine = source.replace("    note.id = len(notes) + 1\n", "    note.title = note.title.strip()\n")
    validate_acceptance_contract({"app/main.py": fine}, {})


def test_request_model_fields_no_approved_request_sends_become_optional(tmp_path):
    import subprocess
    import sys

    from backend.services.generator_service import relax_request_models, validate_acceptance_contract

    source = (
        "from fastapi import FastAPI\nfrom pydantic import BaseModel\napp = FastAPI()\nnotes = []\n"
        "class Note(BaseModel):\n    id: int\n    title: str\n    text: str\n"
        '@app.post("/api/notes")\ndef add(note: Note):\n'
        "    item = {'id': len(notes) + 1, 'title': note.title, 'text': note.text}\n"
        "    notes.append(item)\n    return item\n"
    )
    scope = {"acceptance_checks": [{
        "method": "POST", "path": "/api/notes", "request_json": {"title": "a", "text": "b"},
        "expected_status": 200, "expected_json": {"id": 1, "title": "a", "text": "b"},
    }]}
    fixed = relax_request_models(source, scope)
    assert "    id: Optional[int] = None\n    title: str\n    text: str\n" in fixed
    assert "from typing import Optional" in fixed
    validate_acceptance_contract({"app/main.py": fixed}, scope)
    # Run the repaired app as a module in a separate interpreter: the CI admission gate rejects
    # exec/eval in tests, and importing a file exercises the real handler end to end.
    app_dir = tmp_path / "repaired"
    app_dir.mkdir()
    (app_dir / "main.py").write_text(fixed)
    probe = (
        "from fastapi.testclient import TestClient\nimport main\nclient = TestClient(main.app)\n"
        "created = client.post('/api/notes', json={'title': 'a', 'text': 'b'})\n"
        "missing = client.post('/api/notes', json={'title': 'a'})\n"
        "print(created.status_code, created.json(), missing.status_code)\n"
    )
    run = subprocess.run([sys.executable, "-c", probe], cwd=app_dir, capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    # The server-assigned id is optional; fields the client does send stay required.
    assert run.stdout.strip() == "200 {'id': 1, 'title': 'a', 'text': 'b'} 422"
    assert relax_request_models(source, {}) == source
    assert relax_request_models(fixed, scope) == fixed
