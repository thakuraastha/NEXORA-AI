"""UI → HTTP → test database regressions. External systems are explicitly mocked."""

import copy
import json
import math
import statistics
import re
from contextlib import contextmanager
from urllib.parse import urlsplit

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from backend.core.config import ROOT, settings
from backend.core.database import get_db
from backend.core.security import content_hash
from backend.main import app
from backend.models.tables import Project

FRONTEND = ROOT / "frontend"


class UIBackend:
    def __init__(self, client):
        self.client = client
        self.failures = {}
        self.calls = []
        self.offline = False
        self.runs = [
            {
                "run_id": 42,
                "workflow": "NEXORA CI",
                "commit_sha": "a" * 40,
                "branch": "main",
                "status": "completed",
                "conclusion": "success",
                "url": "https://github.com/test/repo/actions/runs/42",
            }
        ]
        self.models = {
            "provider": "ollama",
            "connected": True,
            "default_model": "codellama:latest",
            "models": [
                {"name": "codellama:latest", "family": "llama", "size_bytes": 3825910662},
                {"name": "test-coder:latest", "family": "test", "size_bytes": 1234567890},
            ],
        }
        self.deliveries = []
        # The Dashboard's platform-health tiles read these on load: Prometheus rule state and the self-test
        # (which runs RAG retrieval) are external systems here, so they are mocked like /api/monitoring.
        self.alerts = []
        # Monitoring loads these on open; Prometheus and the cluster are external here.
        self.history = {"retrieved_at": "now", "failures": {}, "metrics": {}}
        self.topology = {"observed_at": "now", "components": [], "workloads": []}
        self.selftest = {"passed": True, "checks": [{"name": "static_analysis", "passed": True, "ms": 1}]}
        self.deployments = [
            {
                "name": "nexora-app",
                "namespace": "nexora",
                "desired_replicas": 1,
                "ready_replicas": 1,
                "images": ["ghcr.io/test/repo:" + "a" * 40],
                "revision": "1",
                "conditions": [],
                "status": "healthy",
            }
        ]
        self.metrics = {
            "status": "connected",
            "retrieved_at": "2026-10-30T10:00:00Z",
            "grafana_url": "http://localhost:13000/d/nexora",
            "note": "Empty series mean no matching data.",
            "metrics": {
                k: [{"value": [1, "0"]}]
                for k in [
                    "cpu_cores",
                    "memory_bytes",
                    "ready_pods",
                    "restarts",
                    "requests_per_second",
                    "error_rate",
                    "p95_latency_seconds",
                    "available_replicas",
                ]
            },
        }

    def request(self, method, url, **kwargs):
        path = urlsplit(url).path
        headers = kwargs.get("headers", {})
        assert headers.get("Authorization") != "Bearer ", "Empty Bearer header regression"
        self.calls.append((method, path, copy.deepcopy(kwargs)))
        request = httpx.Request(method, url)
        if self.offline:
            raise httpx.ConnectError("Offline test backend", request=request)
        if path in self.failures:
            return httpx.Response(
                self.failures[path], json={"detail": "External integration unavailable"}, request=request
            )
        if method == "POST" and path == "/api/generation-jobs":
            from tests.generation_helpers import generate

            result = generate(self.client, kwargs["json"], headers)
            if result.status_code != 201:
                return httpx.Response(result.status_code, json=result.json(), request=request)
            self.job_result = result.json()
            return httpx.Response(202, json={"job_id": "ui-job", "status": "queued"}, request=request)
        if method == "GET" and path == "/api/generation-jobs/ui-job":
            return httpx.Response(
                200,
                json={"job_id": "ui-job", "status": "completed", "message": "Ready", "result": self.job_result},
                request=request,
            )
        if method == "GET" and path.endswith("/journey"):
            return httpx.Response(
                200,
                json={
                    "project_id": int(path.split("/")[3]),
                    "generation": "saved",
                    "review": "approved",
                    "ci": "success",
                    "release": "awaiting approval",
                    "monitoring": "not deployed",
                    "commit_sha": "a" * 40,
                    "errors": [],
                },
                request=request,
            )
        if method == "GET":
            mocks = {
                "/api/pipelines": self.runs,
                "/api/deliveries": self.deliveries,
                "/api/models": self.models,
                "/api/pipelines/42": {
                    **(self.runs[0] if self.runs else {"run_id": 42}),
                    "jobs": [{"name": "verify", "conclusion": "success"}],
                },
                "/api/deployments": self.deployments,
                "/api/deployments/project-2-preview/pods": [
                    {
                        "name": "pod-1",
                        "phase": "Running",
                        "containers": [{"restartCount": 0}],
                        "images": ["sample:tested"],
                    }
                ],
                "/api/monitoring": self.metrics,
                "/api/monitoring/alerts": self.alerts,
                "/api/monitoring/history": self.history,
                "/api/operations/topology": self.topology,
                "/api/selftest": self.selftest,
            }
            if path in mocks:
                return httpx.Response(200, json=mocks[path], request=request)
        kwargs.pop("timeout", None)
        result = self.client.request(method, path, **kwargs)
        # Starlette may use httpx2 internally; expose the same httpx response type as the real UI transport.
        return httpx.Response(result.status_code, headers=dict(result.headers), content=result.content, request=request)

    def mutate_files(self, pid):
        with contextmanager(app.dependency_overrides[get_db])() as db:
            p = db.get(Project, pid)
            p.files = {**p.files, "README.md": "Changed after review"}
            p.approved_hash = ""
            db.commit()


@pytest.fixture
def ui(client, monkeypatch):
    monkeypatch.syspath_prepend(str(FRONTEND))
    monkeypatch.setattr(settings(), "generation_mode", "template")
    for name, description in [("first-project", "First description"), ("second-project", "Second description")]:
        result = client.post("/api/projects", json={"project_name": name, "description": description}, headers={"Authorization": "Bearer test-secret"})
        assert result.status_code == 201
        with contextmanager(app.dependency_overrides[get_db])() as db:
            p = db.get(Project, result.json()["id"])
            p.files = {
                # A minimal app that passes every generation gate, so findings do not block approval here.
                "app/main.py": (ROOT / "templates/fastapi-hello/app/main.py").read_text(),
                "app/greeting.py": 'def greet():\n    """Greet the caller."""\n    return "Hello"\n',
                "requirements.txt": "fastapi==0.162.0\n",
                "README.md": name,
            }
            db.commit()
    monkeypatch.setattr("backend.api.deadcode.schedule", lambda *a: None)
    from backend.services.project_context import routes, starter_files

    monkeypatch.setattr(
        "backend.api.workflow.complete_json",
        lambda instruction, data, *a, **kw: {
            "requirements": [
                {
                    "id": "tasks",
                    "description": "Task API",
                    "routes": routes(starter_files("fastapi-web" if data.get("browser_app") else "fastapi-tasks")),
                }
            ],
            "proposed_additions": [],
            "limitations": [],
        },
    )
    backend = UIBackend(client)
    monkeypatch.setattr("backend.services.model_service.installed_models", lambda: backend.models)
    monkeypatch.setattr(httpx, "request", backend.request)
    diagnosis = {
        "summary": "Possible application failure",
        "possible_causes": ["Configuration may be incorrect"],
        "evidence": ["Actual failure"],
        "recommended_checks": ["Inspect logs"],
        "corrective_actions": ["Review source"],
        "uncertainty": "Exit code is missing",
        "references": [{"source": "test-runbook.md", "excerpt": "Check the actual exit code"}],
    }
    monkeypatch.setattr("backend.api.diagnostics.diagnose", lambda log, past_incidents=(): diagnosis)

    def proposal(log, path, before, diagnosis):
        after = before + "\n# Reviewed patch\n"
        return {
            "file_path": path,
            "before": before,
            "after": after,
            "explanation": "Suggested test-only change",
            "verification": ["Run isolated tests"],
            "diff": "--- before\n+++ after\n+# Reviewed patch\n",
            "content_hash": content_hash({path: after}),
        }

    monkeypatch.setattr("backend.api.diagnostics.suggest", proposal)
    return backend


TOKEN = "test-secret"


def page(name, token=""):
    """Open a page; with a token the visitor is signed in before the page first reads workspace data."""
    view = AppTest.from_file(str(FRONTEND / "app.py"), default_timeout=30)
    if token:
        view.session_state["admin_token"] = token
    return view.run().switch_page("views/" + name).run()


def button(view, label):
    return next(item for item in view.button if item.label == label)


def field(view, label):
    return next(item for item in view.text_input if item.label == label)


def clean(view):
    assert not view.exception, [x.message for x in view.exception]
    assert not view.error, [x.value for x in view.error]


@pytest.mark.parametrize("name", [p.name for p in sorted((FRONTEND / "views").glob("*.py"))])
def test_every_page_loads_without_auth_or_error_banners(ui, name):
    clean(page("3_AST_Review.py" if name == "10_Dead_Code.py" else name))
    # Without a token only the correlation ID is sent; no credential header of any kind.
    assert all(set(c[2].get("headers", {})) == {"X-Request-ID"} for c in ui.calls)


def test_each_ui_action_sends_one_request_id_to_the_backend(ui):
    view = page("1_Overview.py")
    clean(view)
    loaded = [call[2]["headers"]["X-Request-ID"] for call in ui.calls]
    assert loaded and all(re.fullmatch(r"[0-9a-f]{32}", value) for value in loaded)
    ui.calls.clear()
    view.run()
    rerun = [call[2]["headers"]["X-Request-ID"] for call in ui.calls]
    # Every backend call made for one action shares an ID; the next action gets a new one.
    assert rerun and len(set(rerun)) == 1 and rerun[0] not in loaded


def test_empty_database_pages_have_empty_states(ui):
    ui.client.delete("/api/projects/1", headers={"Authorization": "Bearer test-secret"})
    ui.client.delete("/api/projects/2", headers={"Authorization": "Bearer test-secret"})
    ui.runs = []
    ui.deployments = []
    for name in [
        "1_Overview.py",
        "2_AI_Generator.py",
        "4_CI_CD.py",
        "5_Kubernetes.py",
        "7_AI_Diagnostics.py",
        "8_Rollback_History.py",
    ]:
        view = page(name)
        clean(view)
        assert view.info


def test_token_survives_real_page_navigation(ui):
    view = AppTest.from_file(str(FRONTEND / "app.py"), default_timeout=30).run()
    field(view, "Workspace token").input("test-secret").run()
    view.switch_page("views/1_Overview.py").run()
    assert field(view, "Workspace token").value == "test-secret"
    view.switch_page("views/7_AI_Diagnostics.py").run()
    assert field(view, "Workspace token").value == "test-secret"
    clean(view)


def test_pasted_snippet_is_analyzed_with_the_click_and_results_are_readable(ui):
    view = page("3_AST_Review.py")
    field(view, "Workspace token").input("test-secret").run()
    box = next(item for item in view.text_area if item.label == "Python source")
    assert box.value == "" and box.placeholder.startswith("Paste Python code here")
    button(view, "Analyze without execution").click().run()
    assert any("Paste some Python code" in w.value for w in view.warning)
    # A paste arrives with the click (form), not only after the box loses focus.
    next(item for item in view.text_area if item.label == "Python source").input('def greet():\n    return "Hi"\n')
    button(view, "Analyze without execution").click().run()
    assert not view.exception
    shown = {m.label: m.value for m in view.metric}
    assert shown["Syntax and AST rules"] == "Passed" and shown["Ruff"] == "No findings"
    next(item for item in view.text_area if item.label == "Python source").input("import os\neval('1')\n")
    button(view, "Analyze without execution").click().run()
    shown = {m.label: m.value for m in view.metric}
    assert shown["Syntax and AST rules"].endswith("blocking") and shown["Ruff"] == "1 finding(s)"
    assert any("2-line snippet" in c.value for c in view.caption)


def test_overview_results_survive_other_inputs_and_project_fields_are_scoped(ui):
    view = page("1_Overview.py", TOKEN)
    initial = len(view.metric)
    field(view, "Updated description").input("Unsaved project two").run()
    assert len(view.metric) == initial
    view.checkbox[0].check().run()
    view.selectbox[0].select(1).run()
    assert field(view, "Updated description").value == "First description"
    assert not view.checkbox[0].value
    assert button(view, "Delete project").disabled
    clean(view)


def test_create_validates_before_request_and_roundtrips(ui):
    view = page("1_Overview.py")
    field(view, "Workspace token").input("test-secret").run()
    field(view, "Project name").input("../invalid")
    button(view, "Create project").click().run()
    assert any("lowercase" in e.value for e in view.error)
    assert not any(method == "POST" for method, _, _ in ui.calls)
    field(view, "Project name").input("new-ui-project")
    button(view, "Create project").click().run()
    clean(view)
    assert view.metric[0].value == "3"
    assert any("Project created" in s.value for s in view.success)


def test_saved_source_is_analyzed_before_approval_and_stale_hash_blocks_publish(ui):
    view = page("3_AST_Review.py")
    field(view, "Workspace token").input("test-secret").run()
    assert button(view, "Approve reviewed source").disabled
    next(item for item in view.checkbox if item.label.startswith("I reviewed this exact")).check().run()
    button(view, "Approve reviewed source").click().run()
    assert any("exact source version is approved" in item.value for item in view.success)
    assert button(view, "Publish approved code to GitHub").disabled
    ui.mutate_files(2)
    view.run()
    assert button(view, "Approve reviewed source").disabled
    assert button(view, "Publish approved code to GitHub").disabled


def test_generation_and_invalid_inputs(ui):
    view = page("2_AI_Generator.py")
    field(view, "Workspace token").input("test-secret").run()
    view.text_area[0].input("tiny")
    button(view, "Review app scope").click().run()
    assert any("at least 10" in e.value for e in view.error)
    view.text_area[0].input("Create a simple task management app")
    button(view, "Review app scope").click().run()
    assert button(view, "Generate approved app").disabled
    next(item for item in view.checkbox if item.label.startswith("I approve this scope")).check().run()
    button(view, "Generate approved app").click().run()
    button(view, "Open generated project").click().run()
    clean(view)
    assert view.code
    assert any("Download complete project" in item.label for item in view.get("download_button"))


def test_ci_details_and_authorization(ui):
    view = page("4_CI_CD.py")
    assert button(view, "Dispatch CI on the default branch").disabled
    # Browsing mode shows no workspace projects, so there is no project release evidence to load.
    assert not any(item.label == "Load / refresh project release evidence" for item in view.button)
    assert any("Browsing mode" in item.value for item in view.caption)
    button(view, "Read actual job results").click().run()
    assert any("jobs" in json.loads(item.value) for item in view.json)
    field(view, "Workspace token").input(TOKEN).run()
    assert not button(view, "Dispatch CI on the default branch").disabled
    button(view, "Load / refresh project release evidence").click().run()
    stages = [item.value for item in view.markdown]
    assert any(text.startswith("CI · ") for text in stages) and not any(text.startswith("Ci · ") for text in stages)
    # Job results read earlier stay visible once the run matches the active project's commit.
    assert any("jobs" in json.loads(item.value) for item in view.json)
    clean(view)


def test_kubernetes_details_persist_and_bad_release_input_cannot_submit(ui):
    ui.deployments.append({**ui.deployments[0], "name": "project-2-preview"})
    view = page("5_Kubernetes.py")
    # Browsing mode: no workspace project is active, so nothing can be released.
    assert button(view, "Deploy and verify; recover on failure").disabled
    field(view, "Workspace token").input(TOKEN).run()
    assert any("pod-1" in frame.value.to_string() for frame in view.dataframe), "pod status loads with the page"
    field(view, "Exact tested image").input("latest").run()
    assert button(view, "Deploy and verify; recover on failure").disabled
    assert any("pod-1" in frame.value.to_string() for frame in view.dataframe)
    assert view.warning
    field(view, "Exact tested image").input("ghcr.io/test/repo:" + "a" * 40).run()
    assert not button(view, "Deploy and verify; recover on failure").disabled
    clean(view)


def test_monitoring_empty_series_and_stale_refresh(ui):
    ui.metrics["metrics"]["cpu_cores"] = []
    view = page("6_Monitoring.py")
    clean(view)
    cards = {m.label: m.value for m in view.metric}
    assert cards["CPU usage"] == "No data"
    assert cards["Memory"] != "No data"
    ui.failures["/api/monitoring"] = 503
    button(view, "Refresh live metrics").click().run()
    assert not view.exception
    # the twelve cards, the three target comparisons and the two platform results stay on screen
    assert len(view.metric) == 12 + 3 + 2
    assert any("stale" in w.value for w in view.warning)
    assert any("503" in e.value for e in view.error)
    ui.failures.clear()
    button(view, "Refresh live metrics").click().run()
    clean(view)
    assert not view.warning


def test_diagnosis_and_patch_cannot_follow_a_different_selection(ui):
    view = page("7_AI_Diagnostics.py")
    assert button(view, "Retrieve runbooks and diagnose").disabled
    # Browsing mode shows no workspace projects, so no file patch can be requested.
    assert not any(item.label == "Suggest fix for this file" for item in view.button)
    assert any("Generate a project before requesting a file patch" in item.value for item in view.info)
    field(view, "Workspace token").input("test-secret").run()
    view.text_area[0].input("Actual failure").run()
    button(view, "Retrieve runbooks and diagnose").click().run()
    clean(view)
    assert any("Possible application failure" in x.value for x in view.text)
    button(view, "Suggest fix for this file").click().run()
    clean(view)
    assert view.code[-1].language == "diff"
    # Signing out hides the workspace project, so the patch cannot be approved.
    field(view, "Workspace token").input("").run()
    assert not any(b.label == "Approve patch and stage in project" for b in view.button)
    field(view, "Workspace token").input("test-secret").run()
    assert not button(view, "Approve patch and stage in project").disabled
    view.selectbox[0].select(1).run()
    assert not any(b.label == "Approve patch and stage in project" for b in view.button)
    assert any("project, file or source changed" in x.value for x in view.info)
    view.text_area[0].input("Different failure").run()
    assert any("log changed" in x.value for x in view.warning)


def test_reviewed_patch_stages_only_in_project(ui):
    view = page("7_AI_Diagnostics.py")
    field(view, "Workspace token").input("test-secret").run()
    view.text_area[0].input("Actual failure").run()
    button(view, "Suggest fix for this file").click().run()
    button(view, "Approve patch and stage in project").click().run()
    clean(view)
    assert any("Patch staged" in s.value for s in view.success)
    saved = ui.client.get("/api/projects/2", headers={"Authorization": "Bearer test-secret"}).json()
    assert "# Reviewed patch" in saved["files"]["app/main.py"]
    assert not any("/release" in path or "/rollback" in path for _, path, _ in ui.calls)


def test_rollback_authorization_reason_and_confirmation_are_all_required(ui):
    view = page("8_Rollback_History.py")
    assert button(view, "Request manual rollback").disabled
    field(view, "Workspace token").input("test-secret").run()
    field(view, "Reason").input("Verified test failure").run()
    assert button(view, "Request manual rollback").disabled
    view.checkbox[0].check().run()
    assert not button(view, "Request manual rollback").disabled
    field(view, "Deployment name").input("different-app").run()
    assert not view.checkbox[0].value
    assert button(view, "Request manual rollback").disabled
    clean(view)


def test_unavailable_backend_never_creates_invalid_json_viewer(ui):
    ui.deployments.append({**ui.deployments[0], "name": "project-2-preview"})
    view = page("5_Kubernetes.py")
    ui.offline = True
    button(view, "Refresh deployment history").click().run()
    assert not view.exception
    assert any("Cannot reach" in e.value for e in view.error)
    assert any("stale" in w.value for w in view.warning)
    assert all(item.value != "null" for item in view.json)


def test_unavailable_analyzer_cannot_enable_approval(ui, monkeypatch):
    monkeypatch.setattr(
        "backend.services.ast_service.analyze",
        lambda *a: {
            "valid": True,
            "counts": {},
            "issues": [],
            "tools": {"ruff": {"status": "unavailable"}, "bandit": {"status": "completed"}},
        },
    )
    view = page("3_AST_Review.py")
    field(view, "Workspace token").input("test-secret").run()
    next(item for item in view.checkbox if item.label.startswith("I reviewed this exact")).check().run()
    # A tool that did not run is an error finding: approval is disabled before anyone can click it.
    assert button(view, "Approve reviewed source").disabled
    assert view.error
    assert button(view, "Publish approved code to GitHub").disabled


def test_publish_respects_approval_reserved_branches_and_duplicate_clicks(ui, monkeypatch):
    calls = []

    class GitHub:
        def publish(self, project, body):
            calls.append(body.branch)
            return {
                "pull_request_url": "https://github.com/test/repo/pull/1",
                "commit_sha": "a" * 40,
                "branch": body.branch,
            }

    monkeypatch.setattr("backend.services.github_connections.project_service", lambda db, project_id: GitHub())
    monkeypatch.setattr(
        "backend.services.artifact_validation.validate_runtime",
        lambda files: {"status": "passed", "executor": "kubernetes", "detail": "test double"},
    )
    auth = {"Authorization": "Bearer test-secret"}
    p = ui.client.get("/api/projects/2", headers=auth).json()
    ui.client.post("/api/projects/2/approve", json={"content_hash": p["content_hash"]}, headers=auth)
    ui.client.post("/api/projects/2/validate", json={"content_hash": p["content_hash"], "approved": True}, headers=auth)
    view = page("3_AST_Review.py")
    field(view, "Workspace token").input("test-secret").run()
    next(item for item in view.checkbox if item.label.startswith("Publish this validated")).check().run()
    field(view, "GitHub review branch").input("main").run()
    assert button(view, "Publish approved code to GitHub").disabled
    field(view, "GitHub review branch").input("review-from-ui").run()
    button(view, "Publish approved code to GitHub").click().run()
    view.run()
    assert button(view, "Publish approved code to GitHub").disabled
    assert calls == ["review-from-ui"]


def test_noop_ai_proposal_cannot_invalidate_an_approved_project(ui, monkeypatch):
    def noop(log, path, before, diagnosis):
        return {
            "file_path": path,
            "before": before,
            "after": before,
            "diff": "",
            "explanation": "No justified source change",
            "verification": ["Check configuration"],
            "content_hash": content_hash({path: before}),
        }

    monkeypatch.setattr("backend.api.diagnostics.suggest", noop)
    view = page("7_AI_Diagnostics.py")
    field(view, "Workspace token").input("test-secret").run()
    view.text_area[0].input("Actual failure").run()
    button(view, "Suggest fix for this file").click().run()
    clean(view)
    assert button(view, "Approve patch and stage in project").disabled
    assert any("No file change" in item.value for item in view.info)


def test_landing_page_does_not_claim_another_backend_is_nexora(ui, monkeypatch):
    original = ui.request

    def request(method, url, **kwargs):
        if urlsplit(url).path == "/health":
            return httpx.Response(200, json={"status": "ok"}, request=httpx.Request(method, url))
        return original(method, url, **kwargs)

    monkeypatch.setattr(httpx, "request", request)
    view = AppTest.from_file(str(FRONTEND / "app.py")).run()
    assert not view.exception
    assert not view.success
    assert any("different service" in e.value for e in view.error)


@pytest.mark.parametrize("kind", ["release", "rollback"])
def test_operation_failure_remains_visible_after_history_refresh(ui, kind, monkeypatch):
    view = page("5_Kubernetes.py" if kind == "release" else "8_Rollback_History.py")
    if kind == "release":
        # An incorrect token sees no workspace project, so a release cannot even be submitted.
        field(view, "Workspace token").input("incorrect-test-token").run()
        field(view, "Exact tested image").input("ghcr.io/test/repo:" + "a" * 40).run()
        assert button(view, "Deploy and verify; recover on failure").disabled
        # A token that stops being valid between reading the project and submitting is refused by the backend.
        field(view, "Workspace token").input("test-secret").run()

        def revoked(method, url, **kwargs):
            if method == "POST":
                kwargs["headers"] = {**kwargs.get("headers", {}), "Authorization": "Bearer incorrect-test-token"}
            return ui.request(method, url, **kwargs)

        monkeypatch.setattr(httpx, "request", revoked)
        button(view, "Deploy and verify; recover on failure").click().run()
    else:
        field(view, "Workspace token").input("incorrect-test-token").run()
        field(view, "Reason").input("Investigating a test failure").run()
        view.checkbox[0].check().run()
        button(view, "Request manual rollback").click().run()
    assert not view.exception
    assert any("valid admin token" in e.value for e in view.error)
    assert not view.success
    view.run()
    assert any("valid admin token" in e.value for e in view.error)
    # Rejected authentication must never create a deployment or rollback event.
    auth = {"Authorization": "Bearer test-secret"}
    assert ui.client.get("/api/deployment-history", headers=auth).json() == []
    assert ui.client.get("/api/rollback-history", headers=auth).json() == []


def test_delivery_approval_is_exact_and_requires_token(ui):
    ui.deliveries = [
        {
            "delivery_id": ident,
            "commit_sha": char * 40,
            "image": f"ghcr.io/test/repo:{char * 40}",
            "state": "pending",
            "local_status": None,
            "ci_url": "https://github.com/test/repo/actions/runs/42",
        }
        for ident, char in [(7, "a"), (8, "b")]
    ]
    view = page("4_CI_CD.py")
    # Browsing mode: approval stays locked even after the exact-image confirmation is ticked.
    assert button(view, "Approve and deploy locally").disabled
    view.checkbox[0].check().run()
    assert button(view, "Approve and deploy locally").disabled
    field(view, "Workspace token").input("test-secret").run()
    button(view, "Load / refresh project release evidence").click().run()
    assert button(view, "Approve and deploy locally").disabled
    view.checkbox[0].check().run()
    assert not button(view, "Approve and deploy locally").disabled
    assert next(item for item in view.selectbox if item.label == "Tested delivery request").options == [
        "7 · aaaaaaaaaaaa"
    ]
    clean(view)


def test_delivery_failure_remains_visible_after_refresh(ui):
    ui.deliveries = [
        {
            "delivery_id": 7,
            "commit_sha": "a" * 40,
            "image": "ghcr.io/test/repo:" + "a" * 40,
            "state": "pending",
            "local_status": None,
            "ci_url": "https://github.com/test/repo/actions/runs/42",
        }
    ]
    ui.failures["/api/deliveries/7/approve"] = 409
    view = page("4_CI_CD.py", TOKEN)
    button(view, "Load / refresh project release evidence").click().run()
    view.checkbox[0].check().run()
    button(view, "Approve and deploy locally").click().run()
    assert any("Last delivery request failed" in error.value for error in view.error)
    assert not view.exception


def test_generator_submits_selected_model(ui):
    view = page("2_AI_Generator.py")
    field(view, "Workspace token").input("test-secret").run()
    next(item for item in view.selectbox if item.label == "Generation model").select("test-coder:latest").run()
    button(view, "Review app scope").click().run()
    clean(view)
    calls = [
        kwargs["json"] for method, path, kwargs in ui.calls if method == "POST" and path == "/api/generation-plans"
    ]
    assert calls[-1]["model"] == "test-coder:latest"


def test_generator_without_models_preserves_saved_source(ui):
    ui.models.update({"connected": False, "models": []})
    view = page("2_AI_Generator.py", TOKEN)
    button(view, "Review app scope").click().run()
    assert any("Choose an installed" in error.value for error in view.error)
    assert not any(path == "/api/generation-jobs" and method == "POST" for method, path, _ in ui.calls)
    button(view, "Load project files").click().run()
    assert view.code
    assert not view.exception


def test_starter_ideas_update_prompt_and_template(ui):
    view = page("2_AI_Generator.py")
    button(view, "Study notes").click().run()
    template = next(item for item in view.selectbox if item.label == "Template")
    assert template.value == "fastapi-notes"
    # The page offers exactly the profiles /api/generation-capabilities advertises.
    from backend.services.generator_service import PROFILES

    assert list(template.options) == [item["name"] for item in PROFILES]
    assert "study notes" in view.text_area[0].value
    assert not any(method == "POST" for method, _, _ in ui.calls)
    clean(view)


def test_dead_code_management_review_and_proposal_flow(ui, monkeypatch):
    from sqlalchemy.orm import sessionmaker
    from backend.services.deadcode.scans import run_scan

    def synchronous_scan(identifier, db):
        run_scan(identifier, sessionmaker(bind=db.get_bind(), expire_on_commit=False))

    monkeypatch.setattr("backend.api.deadcode.schedule", synchronous_scan)
    view = page("3_AST_Review.py")
    # Browsing mode shows no workspace projects and says to sign in (projects are private to a workspace).
    assert any("Sign in to see your projects" in info.value for info in view.info)
    assert not any("Create an app first" in info.value for info in view.info)
    assert any("Browsing mode" in item.value for item in view.caption)
    assert not view.tabs
    field(view, "Workspace token").input("test-secret").run()
    next(item for item in view.selectbox if item.label == "Source").select("Saved generated project").run()
    button(view, "Start static scan").click().run()
    clean(view)
    assert any(item.label == "Inspect candidate" for item in view.selectbox)
    next(item for item in view.selectbox if item.label == "Set review status").select("confirmed_unused").run()
    assert any(item.label == "Review note / suppression reason" for item in view.text_area)
    view.text_area[[item.label for item in view.text_area].index("Review note / suppression reason")].input(
        "Reviewed all callers and application scope"
    ).run()
    button(view, "Save review").click().run()
    clean(view)
    bundle = next(item for item in view.multiselect if item.label == "Confirmed candidates to include")
    bundle.select(bundle.options[0]).run()
    button(view, "Propose removal bundle").click().run()
    clean(view)
    assert any("--- a/" in code.value for code in view.code)
    button(view, "Check source version and static validation").click().run()
    clean(view)
    assert any("applicable_not_behaviorally_tested" in item.value for item in view.json)


def test_embedded_dead_code_empty_state_does_not_hide_github_tab(ui):
    view = page("3_AST_Review.py")
    clean(view)
    # A tokenless visitor sees no workspace project, so no review tabs at all.
    assert not view.tabs
    view = page("3_AST_Review.py", TOKEN)
    clean(view)
    assert [tab.label for tab in view.tabs][-2:] == ["Dead-code review", "GitHub changes"]


def test_developer_scope_editor_avoids_model_planning(ui, monkeypatch):
    monkeypatch.setattr(
        "backend.api.workflow.complete_json", lambda *a, **kw: pytest.fail("Manual scope must not call a model")
    )
    view = page("2_AI_Generator.py")
    field(view, "Workspace token").input("test-secret").run()
    next(item for item in view.radio if item.label == "Scope authoring").set_value("Developer JSON").run()
    next(item for item in view.text_area if item.label == "Developer-authored scope JSON").input(
        json.dumps(
            {
                "requirements": [
                    {
                        "id": "browser",
                        "description": "Browser calculator and Add API",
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
        )
    )
    button(view, "Save developer scope").click().run()
    clean(view)
    assert any(call[1] == "/api/generation-plans/manual" for call in ui.calls)
    assert button(view, "Generate approved app").disabled


def test_github_account_can_be_linked_from_the_github_page(ui, monkeypatch, tmp_path):
    from tests.test_github_account import FakeAccount

    monkeypatch.setattr(settings(), "github_credentials_file", str(tmp_path / "credentials.json"))
    monkeypatch.setattr(settings(), "kube_write_config", "")
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    monkeypatch.setattr("backend.api.github_account.GitHubAccountClient", FakeAccount)
    view = AppTest.from_file(str(FRONTEND / "app.py"), default_timeout=30)
    view.session_state["admin_token"] = "test-secret"
    view = view.run().switch_page("views/11_GitHub_Workspace.py").run()
    clean(view)
    assert any(item.label == "Create a GitHub token" for item in view.get("link_button"))
    field(view, "GitHub personal access token").input("github_pat_ui_test_token")
    next(item for item in view.button if item.label == "Connect GitHub account").click().run()
    clean(view)
    assert any("Connected as @octo" in item.value for item in view.success)
    view.run()
    assert any("github.com/octo" in item.value for item in view.markdown)
    button(view, "Refresh my repositories").click().run()
    clean(view)
    assert next(item for item in view.selectbox if item.label == "Your repositories").value == "octo/private-app"


def test_github_page_understands_and_stages_multi_file_changes(ui, monkeypatch):
    from backend.api import repositories
    from tests.test_repository_workspace import FakeGitHub

    fake = FakeGitHub()
    monkeypatch.setattr(repositories, "GitHubService", lambda **kw: fake)
    monkeypatch.setattr(repositories.connections, "service", lambda *a: fake)
    created = ui.client.post(
        "/api/repositories/connections",
        json={"repository": "owner/private", "use_workspace_credential": True},
        headers={"Authorization": "Bearer test-secret"},
    )
    assert created.status_code == 201
    view = AppTest.from_file(str(FRONTEND / "app.py"), default_timeout=30)
    view.session_state["admin_token"] = "test-secret"
    view.session_state["github.account"] = {"connected": False, "help": ""}
    view = view.run().switch_page("views/11_GitHub_Workspace.py").run()
    clean(view)
    assert [tab.label for tab in view.tabs][:3] == ["Understand code", "Make changes", "Dead code"]
    button(view, "Load repository snapshot").click().run()
    button(view, "Show file outline").click().run()
    clean(view)
    assert view.dataframe, "outline table missing"
    field(view, "New file path").input("app/health.py")
    next(item for item in view.text_area if item.label == "New file content").input("def health():\n    return 1\n")
    view.run()
    button(view, "Stage new file").click().run()
    button(view, "Stage deletion").click().run()
    clean(view)
    assert any("`add` app/health.py" in item.value for item in view.markdown)
    assert any("`delete` app/main.py" in item.value for item in view.markdown)
    button(view, "Prepare exact diff for review").click().run()
    clean(view)
    assert any("/dev/null" in item.value for item in view.code)
    assert any("1 added" in item.value and "1 deleted" in item.value for item in view.caption)
    assert not any(method == "POST" for method, _, _ in fake.calls)


def test_review_files_activates_the_selected_project_before_switching(ui):
    view = page("1_Overview.py", TOKEN)
    target = next(item for item in view.button if item.label == "Review files →" and item.key.endswith(".2"))
    target.click().run()
    clean(view)
    assert view.session_state["active.project"] == 2
    assert view.title[0].value == "Code review"
    selected = next(item for item in view.selectbox if item.label == "Active project")
    assert selected.value == 2


def test_start_local_models_waits_until_ollama_is_ready(ui, monkeypatch):
    ready = copy.deepcopy(ui.models)
    ui.models.clear()
    ui.models.update({"provider": "ollama", "connected": False, "paused": True, "models": [], "message": "Local models are paused"})
    original = ui.request
    state = {"polls": 0}

    def request(method, url, **kwargs):
        path = urlsplit(url).path
        if method == "POST" and path == "/api/deployments/ollama/power":
            ui.models.clear()
            ui.models.update({"provider": "ollama", "connected": False, "starting": True, "models": [], "message": "starting"})
            return httpx.Response(200, json={"state": "starting", "enabled": True}, request=httpx.Request(method, url))
        if method == "GET" and path == "/api/models" and ui.models.get("starting"):
            state["polls"] += 1
            if state["polls"] >= 2:
                ui.models.clear()
                ui.models.update(copy.deepcopy(ready))
        return original(method, url, **kwargs)

    monkeypatch.setattr(httpx, "request", request)
    monkeypatch.setenv("NEXORA_MODEL_POLL_SECONDS", "0")
    view = page("2_AI_Generator.py")
    field(view, "Workspace token").input("test-secret").run()
    button(view, "Start local models").click().run()
    clean(view)
    assert state["polls"] >= 2
    assert any("Connected to Ollama" in item.value for item in view.markdown)
    assert not any("unavailable" in item.value.lower() for item in view.info)


def test_approved_navigation_and_access_survive_reruns(ui):
    view = AppTest.from_file(str(FRONTEND / "app.py"), default_timeout=30).run()
    assert view.title[0].value == "Dashboard"
    groups = [e.label for e in view.sidebar.expander]
    assert groups == ["Development", "CI/CD", "Infrastructure", "Security", "Observability", "Reliability", "Intelligence", "Administration", "Workspace Access"]
    assert not any(view.session_state["nav." + name] for name in groups[:-1])
    field(view, "Workspace token").input("test-secret").run()
    view.switch_page("views/20_Security.py").run()
    clean(view)
    assert view.session_state["nav.Security"]
    selected = view.session_state["active.project"]
    view.session_state["nav.Security"] = False
    view.run()
    assert not view.session_state["nav.Security"]
    view.switch_page("views/16_Pipelines.py").run()
    clean(view)
    assert view.session_state["nav.CI/CD"]
    assert view.session_state["active.project"] == selected
    assert field(view, "Workspace token").value == "test-secret"


def test_cached_response_is_never_reused_for_another_token(ui):
    view = AppTest.from_file(str(FRONTEND / "app.py"), default_timeout=30).run()
    original = len([c for c in ui.calls if c[1] == "/api/projects"])
    field(view, "Workspace token").input("test-secret").run()
    assert len([c for c in ui.calls if c[1] == "/api/projects"]) > original
    clean(view)


def test_new_studio_endpoints_keep_operator_auth_and_do_not_expose_secrets(client):
    for path in ["configuration", "knowledge", "integrations/terraform"]:
        assert client.get("/api/studio/" + path).status_code == 401
        response = client.get("/api/studio/" + path, headers={"Authorization": "Bearer test-secret"})
        assert response.status_code == 200
        assert "test-secret" not in response.text
    cfg = client.get("/api/studio/configuration", headers={"Authorization": "Bearer test-secret"}).json()
    assert "admin_token" not in cfg['settings'] and "github_token" not in cfg['settings']
    assert client.get('/api/studio/integrations/unknown', headers={"Authorization": "Bearer test-secret"}).status_code == 404


def test_platform_copy_is_emoji_free_without_rewriting_source_or_user_input(ui):
    import re
    pattern = re.compile(r"[\U0001F000-\U0001FAFF\u2600-\u27BF]")
    for path in FRONTEND.rglob('*.py'):
        assert not pattern.search(path.read_text()), path
    from client import professional_text
    original = 'Source literal: ' + chr(0x1F680)
    assert chr(0x1F680) not in professional_text(original)
    assert original.endswith(chr(0x1F680))


@pytest.mark.parametrize('name', ['18_Rollouts.py', '19_Terraform.py', '22_Policies.py', '24_Chaos.py',
                                  '25_Knowledge.py', '28_Audit.py', '29_Configuration.py'])
def test_operator_evidence_pages_use_real_backend_contracts(ui, name):
    view = page(name)
    field(view, "Workspace token").input("test-secret").run()
    clean(view)
    assert any(call[1].startswith('/api/studio/') or call[1] in {'/api/audit', '/api/healing/runs'} for call in ui.calls)


def test_developer_assistant_keeps_inference_locked_in_browsing_mode(ui):
    view = page('15_Assistant.py')
    # Browsing mode shows no workspace project, so inference is not reachable at all.
    assert not view.chat_input
    assert any("Browsing mode" in item.value for item in view.caption)
    field(view, "Workspace token").input("test-secret").run()
    assert not view.chat_input[0].disabled
    clean(view)


def mock_get(monkeypatch, ui, responses):
    """Serve extra GET payloads in front of the UI test backend; everything else passes through."""
    def request(method, url, **kwargs):
        path = urlsplit(url).path
        if method == "GET" and path in responses:
            ui.calls.append((method, path, copy.deepcopy(kwargs)))
            return httpx.Response(200, json=responses[path], request=httpx.Request(method, url))
        return ui.request(method, url, **kwargs)

    monkeypatch.setattr(httpx, "request", request)


def badges(view):
    return [item.value for item in view.markdown if "-badge[" in item.value]


def healing_run(identifier, state):
    return {"id": identifier, "namespace": "nexora-chaos", "deployment": "chaos-shop", "status": state,
            "alert": "KubePodCrashLooping", "message": "Recorded message", "detected_at": "2026-12-01T10:00:00",
            "diagnosed_at": None, "validated_at": None, "resolved_at": None, "plan": None, "validation": None,
            "content_hash": "h"}


def test_self_healing_runs_show_canonical_badges_and_remediation(ui, monkeypatch):
    runs = [healing_run(1, "redeploy_failed"), healing_run(2, "healed"), healing_run(3, "needs_human"),
            healing_run(4, "brand_new_state")]
    mock_get(monkeypatch, ui, {"/api/healing/runs": runs, **{f"/api/healing/runs/{r['id']}": {} for r in runs}})
    view = page("13_Self_Healing.py")
    field(view, "Workspace token").input("test-secret").run()
    clean(view)
    labels = [item.label for item in view.expander]
    assert any("Failed (redeploy_failed)" in label for label in labels)
    assert any("Recovered (healed)" in label for label in labels)
    assert any("Unknown (brand_new_state)" in label for label in labels)
    shown = badges(view)
    assert ":red-badge[:material/error: Failed] `redeploy_failed`" in shown
    assert ":orange-badge[:material/block: Blocked] `needs_human`" in shown
    assert ":gray-badge[:material/help: Unknown] `brand_new_state`" in shown
    assert not any("green-badge" in value for value in shown)
    captions = [item.value for item in view.caption]
    assert any("Post-deploy verification failed" in text for text in captions)
    assert any("does not recognise" in text for text in captions)


def test_pipelines_and_releases_use_the_shared_status_badges(ui):
    ui.runs = [{**ui.runs[0], "conclusion": "failure"},
               {**ui.runs[0], "run_id": 43, "status": "in_progress", "conclusion": None}]
    view = page("16_Pipelines.py")
    clean(view)
    labels = [item.label for item in view.expander]
    assert any(label.endswith("· Failed (failure)") for label in labels)
    assert any(label.endswith("· Running (in_progress)") for label in labels)
    assert ":red-badge[:material/error: Failed] `failure`" in badges(view)
    view = page("4_CI_CD.py", TOKEN)
    button(view, "Load / refresh project release evidence").click().run()
    clean(view)
    assert any(item.label.endswith("· Failed (failure)") for item in view.expander)


def test_incident_outcomes_are_canonical_states(ui, monkeypatch):
    rows = [{"incident_id": n, "summary": "Crash loop", "outcome": outcome, "occurrences": 1, "source": "self-healing",
             "root_cause": "Bad image", "fix": "", "fix_file": "", "resolution": "", "seen_at": ""}
            for n, outcome in enumerate(["resolved: validated fix deployed", "fix deployed then rolled back",
                                         "unresolved"], 1)]
    mock_get(monkeypatch, ui, {"/api/incidents": rows})
    view = page("12_Incident_Memory.py")
    field(view, "Workspace token").input("test-secret").run()
    clean(view)
    shown = badges(view)
    assert any(value.startswith(":violet-badge[:material/healing: Recovered]") for value in shown)
    assert any(value.startswith(":red-badge[:material/error: Failed]") for value in shown)
    assert any(value.startswith(":yellow-badge[:material/warning: Degraded]") for value in shown)


def test_watchdog_signals_and_overdue_heartbeats_are_not_shown_as_healthy(ui, monkeypatch):
    overview = {"reliability": {}, "incidents": [{"correlation_key": "chaos/chaos-shop", "severity": "critical",
                                                  "signals": [{"source": "watchdog", "kind": "crashloop",
                                                               "status": "escalated", "occurrences": 3,
                                                               "attempts": 3, "summary": "Crash loop",
                                                               "recovery_log": []}]}],
                "heartbeats": [{"name": "backup", "status": "ok", "age_seconds": 9000, "deadline_seconds": 600}]}
    mock_get(monkeypatch, ui, {"/api/operations/overview": overview, "/api/selftest": {}})
    view = page("14_Operations.py")
    field(view, "Workspace token").input("test-secret").run()
    clean(view)
    assert ":orange-badge[:material/block: Blocked] `escalated`" in badges(view)
    assert view.dataframe[-1].value["state"].tolist() == ["Degraded (overdue)"]


def test_rollouts_show_controller_phase_and_integration_state(ui, monkeypatch):
    item = {"kind": "Rollout", "name": "nexora-canary", "namespace": "nexora-delivery",
            "status": {"phase": "Degraded", "message": "ProgressDeadlineExceeded"}}
    mock_get(monkeypatch, ui, {"/api/studio/integrations/rollouts": {"status": "Connected", "items": [item],
                                                                      "detail": "Read-only observation."}})
    view = page("18_Rollouts.py")
    field(view, "Workspace token").input("test-secret").run()
    clean(view)
    shown = badges(view)
    assert ":green-badge[:material/check_circle: Successful] `Connected` integration" in shown
    assert ":yellow-badge[:material/warning: Degraded] controller phase" in shown
    assert "nexora-canary · Degraded" in [e.label for e in view.main.expander]


def test_chaos_and_benchmarks_show_not_measured_instead_of_numbers(ui, monkeypatch):
    mock_get(monkeypatch, ui, {
        "/api/healing/runs": [healing_run(7, "cleared")],
        "/api/operations/overview": {"reliability": {"window_days": 7, "healing_runs": 0, "healed": 0,
                                                     "healing_success_rate": None, "healing_mttr_seconds": None}},
    })
    view = page("24_Chaos.py")
    field(view, "Workspace token").input("test-secret").run()
    clean(view)
    assert view.dataframe[-1].value["state"].tolist() == ["Recovered (cleared)"]
    metrics = {m.label: m.value for m in view.metric}
    # A cleared run is recovered but not a verified heal, so no heal time is invented for it.
    # It is also not a decided run, so it counts neither as healed nor as failed.
    assert metrics["Healed, all decided runs"] == metrics["Healed, last 0 decided runs"]
    assert metrics["Median detection to verified heal"] == "not measured"
    assert [metrics["Healed in window"], metrics["Mean detection to verified heal"]] == ["not measured yet"] * 2
    assert any("Not measured yet" in item.value for item in view.caption)
    view = page("26_Benchmarks.py")
    clean(view)
    # Recorded chaos and baseline results are shown as measured; the unrun ablation is one caption, not a table.
    comparison = view.dataframe[0].value
    assert list(comparison["baseline"]) == ["B", "C", "D", "E", "A"]
    assert comparison.set_index("baseline").loc["B", "recovered"] == 0 and comparison.set_index("baseline").loc["A", "experiments"] == 0
    assert any("No controller ablation run is recorded" in item.value for item in view.caption)
    assert not any(item.value.startswith("Not measured yet") for item in view.info)


def test_account_page_registers_a_developer_shows_the_token_once_and_manages_tokens(ui, monkeypatch):
    from backend.core.config import settings
    from backend.services import accounts

    monkeypatch.setattr(settings(), "registration_open", True)
    monkeypatch.setattr(settings(), "registration_per_hour", 50)
    accounts._register_times.clear()
    view = page("30_Account.py")
    clean(view)
    assert [t.label for t in view.tabs][:2] == ["Sign in with a token", "Create a developer account"]
    field(view, "Username").input("ui-dev")  # inside a form: submitted together with the button
    next(b for b in view.button if b.label == "Create account").click().run()
    clean(view)
    token = view.session_state["admin_token"]
    assert token.startswith("nxr_") and any(token in c.value for c in view.code), "shown once on the page"
    metrics = {m.label: m.value for m in view.metric}
    assert metrics["Account"] == "ui-dev" and metrics["Workspace role"] == "admin" and metrics["Platform owner"] == "no"
    view.run()
    assert not any(token in c.value for c in view.code), "the token is not shown again"
    # The developer's own token list holds exactly its first token; the owner's projects are not visible to it.
    assert [r["name"] for r in ui.client.get("/api/auth/tokens", headers={"Authorization": "Bearer " + token}).json()] == ["first token"]
    assert ui.client.get("/api/projects", headers={"Authorization": "Bearer " + token}).json() == []



def test_workspace_accounts_see_only_their_pages(ui, monkeypatch):
    """Registered developers get no menu entries for platform pages that would only answer 403."""
    from navigation import GROUPS, WORKSPACE_PAGES, visible

    from backend.core.config import settings
    from backend.services import accounts

    monkeypatch.setattr(settings(), "registration_open", True)
    monkeypatch.setattr(settings(), "registration_per_hour", 50)
    accounts._register_times.clear()
    token = ui.client.post("/api/auth/register", json={"username": "menu-dev"}).json()["token"]
    assert ui.client.get("/api/access", headers={"Authorization": "Bearer " + token}).json()["platform"] is False
    assert ui.client.get("/api/access", headers={"Authorization": "Bearer test-secret"}).json()["platform"] is True
    names = [name for _, pages in GROUPS.values() for name, _, _ in pages]
    assert WORKSPACE_PAGES <= set(names)
    assert all(visible(n, True) for n in names), "the platform owner keeps every page"
    hidden = {n for n in names if not visible(n, False)}
    assert {"28_Audit", "9_Workspace_Operations", "13_Self_Healing", "5_Kubernetes", "24_Chaos"} <= hidden
    view = page("30_Account.py", token=token)
    clean(view)
    assert view.session_state["workspace.access"]["platform"] is False


def research_record():
    return json.loads((ROOT / "docs/research/results.json").read_text())


def chart_frames(view):
    """The data behind every st.bar_chart / st.line_chart on the page, as DataFrames."""
    import pyarrow as pa

    return [pa.ipc.open_stream(chart.proto.datasets[0].data.data).read_pandas()
            for chart in view.get("vega_lite_chart")]


def truncated_percent(part, whole):
    return math.floor(part * 1000 / whole) / 10


def test_benchmarks_headline_and_findings_are_computed_from_the_recorded_results(ui):
    record = research_record()
    runs = [dict(run, baseline=report["baseline"]) for report in record["reports"] for run in report["results"]]
    complete = [run for run in runs if run["baseline"] == "E"]
    kubernetes = [run for run in runs if run["baseline"] == "B"]
    # The headline is complete NEXORA (baseline E); the control and ablations are compared below it.
    recovered = sum(run.get("recovered") is True for run in complete)
    correct = sum(run.get("remediation_correct") is True for run in complete)
    view = page("26_Benchmarks.py")
    clean(view)
    metrics = {m.label: m.value for m in view.metric}
    assert metrics["Experiments recorded"] == str(len(runs))
    count, total, percent = re.fullmatch(r"(\d+) of (\d+) \(([\d.]+)%\)", metrics["Recovered (complete NEXORA)"]).group(1, 2, 3)
    assert int(count) == recovered and int(total) == len(complete)
    assert float(percent) == truncated_percent(recovered, len(complete))
    assert float(percent) <= 100 * recovered / len(complete), "never rounded up"
    assert float(metrics["Correct remediation (complete NEXORA)"].rstrip("%")) == truncated_percent(correct, len(complete))
    detect = statistics.median(run["time_to_detect_s"] for run in complete if run.get("time_to_detect_s") is not None)
    recover = statistics.median(run["time_to_recover_s"] for run in complete if run.get("time_to_recover_s") is not None)
    assert float(metrics["Median time to detect (complete NEXORA)"].removesuffix(" s")) == detect
    assert float(metrics["Median time to recover (complete NEXORA)"].removesuffix(" s")) == recover

    # Baseline B is shown as the failure it is: 0% recovery, in the table and in the chart.
    table = view.dataframe[0].value.set_index("baseline")
    assert table.loc["B", "recovered"] == 0 and table.loc["B", "recovery rate"] == f"0 of {len(kubernetes)} (0%)"
    assert table.loc["A", "recovery rate"] == "not measured" and table.loc["A", "experiments"] == 0
    charts = chart_frames(view)
    assert len(charts) >= 4, "recovery, timing, per-fault and diagnosis charts render"
    rates = charts[0].set_index("configuration")["recovered (% of runs)"]
    assert next(v for k, v in rates.items() if k.startswith("B ")) == 0
    assert next(v for k, v in rates.items() if k.startswith("E ")) == 100 * sum(r["recovered"] for r in complete) / len(complete)

    findings = next(item.value for item in view.markdown if item.value.startswith("- Without NEXORA"))
    assert 3 <= findings.count("\n- ") + 1 <= 6
    assert f"{sum(r['recovered'] for r in kubernetes)} of {len(kubernetes)} injected faults recovered" in findings
    assert f"recovered {sum(r['recovered'] for r in complete)} of {len(complete)}" in findings
    slow = [r for r in complete if r["fault"] == "slow-response"]
    missed = sum(r.get("diagnosis_names_cause") is not True for r in slow)
    assert f"slow-response in {missed} of {len(slow)} complete-NEXORA runs" in findings
    captions = [item.value for item in view.caption]
    assert all(caveat in captions for caveat in record["caveats"])
    assert any("No controller ablation run is recorded" in text for text in captions)


def test_benchmarks_without_recorded_results_show_an_empty_state(ui, monkeypatch):
    mock_get(monkeypatch, ui, {"/api/research/results": {"status": "not_recorded", "reports": []}})
    view = page("26_Benchmarks.py")
    clean(view)
    assert any("No chaos or research results are recorded" in item.value for item in view.info)
    assert not view.metric and not view.get("vega_lite_chart")


def test_chaos_page_computes_outcomes_from_recorded_healing_runs(ui):
    from datetime import datetime, timedelta, timezone

    from backend.models.tables import HealingRun

    start = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0) - timedelta(days=3)
    rows = [("healed", "KubePodCrashLooping", "rollback", 0, 300),
            ("healed", "NexoraHighLatency", "increase_memory", 0, 421),
            ("redeploy_failed", "KubePodCrashLooping", "rollback", 2, 50),
            ("needs_human", "KubePodCrashLooping", None, 2, None)]
    with contextmanager(app.dependency_overrides[get_db])() as db:
        for state, alert, kind, day, heal in rows:
            detected = start + timedelta(days=day)
            db.add(HealingRun(fingerprint="f" * 64, namespace="nexora-chaos", deployment="chaos-shop", status=state,
                              alert=alert, plan_json={"kind": kind} if kind else {}, detected_at=detected,
                              resolved_at=detected + timedelta(seconds=heal) if heal is not None else None))
        db.commit()
    view = page("24_Chaos.py")
    field(view, "Workspace token").input("test-secret").run()
    clean(view)
    healed = [heal for state, _, _, _, heal in rows if state == "healed"]
    metrics = {m.label: m.value for m in view.metric}
    assert metrics["Self-healing runs"] == str(len(rows))
    # All four runs reached a decision (healed, redeploy_failed, needs_human): every failure counts.
    assert metrics["Healed, all decided runs"] == f"{len(healed)} of {len(rows)} ({truncated_percent(len(healed), len(rows)):g}%)"
    assert metrics[f"Healed, last {len(rows)} decided runs"] == metrics["Healed, all decided runs"]
    minutes, rest = divmod(round(statistics.median(healed)), 60)
    assert metrics["Median detection to verified heal"] == f"{minutes} min {rest} s"
    assert metrics["Healed in window"] == metrics["Healed, all decided runs"]
    states = view.dataframe[0].value.set_index("state")["runs"]
    assert states["Recovered (healed)"] == 2 and states["Failed (redeploy_failed)"] == 1
    assert states["Blocked (needs_human)"] == 1
    kinds = view.dataframe[1].value.set_index("remediation kind")
    assert kinds.loc["rollback", "healed"] == "1 of 2 (50%)" and kinds.loc["no plan recorded", "runs"] == 1
    outcome, _, per_alert, timeline = chart_frames(view)
    assert dict(zip(outcome["outcome"], outcome["runs"])) == {"Failed": 1, "Blocked": 1, "Recovered": 2}
    # Multi-series charts are sent long-form (alert, series, value); pivot back to one row per alert.
    per_alert = per_alert.pivot(index="alert", columns=per_alert.columns[1], values=per_alert.columns[2])
    assert per_alert.loc["KubePodCrashLooping"].to_dict() == {"Failed": 1, "Blocked": 1, "Recovered": 1}
    assert per_alert.loc["NexoraHighLatency"].to_dict() == {"Failed": 0, "Blocked": 0, "Recovered": 1}
    # Every day between the first and last detection is on the timeline, including the day with no runs.
    assert timeline["self-healing runs"].tolist() == [2, 0, 2]
