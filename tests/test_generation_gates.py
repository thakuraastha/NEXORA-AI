"""Generation gates: persisted findings bound to the content hash, the approval refusal, review_blocked jobs,
fail-closed JavaScript checking, UI request targets vs FastAPI routes, single-use scope plans, the retired
synchronous endpoint, one profile list, and runtime validation after a code fix. Models and Kubernetes are faked.
"""

import json
import re
import shutil
from contextlib import contextmanager

import pytest
from sqlalchemy import select

from backend.core.config import ROOT, settings
from backend.core.database import get_db
from backend.core.security import content_hash
from backend.main import app
from backend.models.tables import ApprovalRecord, ArtifactCheck, GenerationJob, Project
from backend.services import generation_findings, generator_service
from backend.services.project_context import starter_files
from backend.services.wiring_check import findings as wiring
from tests.generation_helpers import AUTH, generate, plan

MAIN = '''from fastapi import FastAPI, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import make_asgi_app

app = FastAPI()
app.mount("/metrics", make_asgi_app())
app.mount("/assets", StaticFiles(directory="web/assets"), name="assets")
tasks = {}


@app.get("/health")
def health():
    """Liveness."""
    return {"status": "ok"}


@app.get("/")
def index():
    """The page."""
    return FileResponse("web/index.html")


@app.get("/tasks")
def list_tasks():
    """All tasks."""
    return list(tasks.values())


@app.post("/tasks", status_code=201)
def add_task(task: dict):
    """Create a task."""
    tasks[len(tasks) + 1] = task
    return task


@app.put("/tasks/{task_id}")
def save_task(task_id: int, task: dict):
    """Replace a task."""
    tasks[task_id] = task
    return task


@app.delete("/tasks/{task_id}", status_code=204)
def remove_task(task_id: int):
    """Delete a task."""
    tasks.pop(task_id, None)
    return Response(status_code=204)


@app.get("/stats")
def stats():
    """Never called by the page."""
    return {"count": len(tasks)}
'''
PAGE = '<html><body><form id="add"></form><script type="module" src="/assets/app.js"></script></body></html>'
GOOD_JS = '''"use strict";
const API = "/tasks";
// fetch("/a/commented/out/call") is ignored
async function api(path, options = {}) {
  const response = await fetch(API + path, {headers: {"Content-Type": "application/json"}, ...options});
  return response.json();
}
export async function load() { return api(""); }
export async function add(title) { return api("", {method: "POST", body: JSON.stringify({title})}); }
export async function save(id, task) { return api(`/${id}`, {method: "PUT", body: JSON.stringify(task)}); }
const remove = async (id) => {
  await fetch(`/tasks/${encodeURIComponent(id)}`, { method: "DELETE" });
};
document.getElementById("add").addEventListener("click", () => remove(1));
const style = await fetch("/assets/style.css");
'''
BAD_JS = '''"use strict";
await fetch("/tasks/done", {method: "PATCH"});
await fetch(`/notes/${id}`);
const url = "/tasks" +
  "/" + id;
await fetch(url, {method: "PATCH"});
await fetch(someComputedUrl);
await fetch("https://tracker.example/collect");
const request = new XMLHttpRequest();
request.open("GET", "/nothing");
'''


# Without node a browser project always has the "node missing" error finding (fail closed), so tests of a
# clean browser project need node; the missing-node behaviour itself is tested with node hidden.
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def web_project(js, page=PAGE, main=MAIN):
    return {"app/main.py": main, "web/index.html": page, "web/assets/app.js": js, "web/assets/style.css": "body{}"}


def by(items, severity):
    return [item for item in items if item["severity"] == severity]


# ---- UI request targets against FastAPI routes ------------------------------------------------------------


def test_wired_ui_has_no_wiring_errors_and_reports_the_route_it_never_calls():
    items = wiring(web_project(GOOD_JS))
    assert by(items, "error") == [] and by(items, "warning") == []
    assert [item["message"] for item in by(items, "info")] == ["Route GET /stats is defined but the UI never calls it"]


def test_unmatched_external_and_unresolvable_calls_are_reported():
    items = wiring(web_project(BAD_JS, page=PAGE + '<form action="/submit" method="post"></form>'))
    errors = {re.split(r" but |;", item["message"])[0] for item in by(items, "error")}
    assert errors == {
        "UI calls PATCH /tasks/done",  # literal segment: method mismatch, PUT/DELETE exist
        "UI calls GET /notes/{…}",  # no such resource
        "UI calls PATCH /tasks/{…}",  # multi-line concatenation, dynamic id
        "UI calls external URL https://tracker.example/collect",
        "UI calls GET /nothing",  # XMLHttpRequest
        "UI calls POST /submit",  # form action
    }
    assert "defined only for DELETE, PUT" in next(i["message"] for i in items if "PATCH /tasks/done" in i["message"])
    assert [item["rule"] for item in by(items, "warning")] == ["unresolved-target"]
    assert by(items, "warning")[0]["line"] == 7


def test_a_dynamic_segment_matches_only_a_path_parameter():
    js = 'await fetch(`/tasks/${kind}`);\n'  # GET /tasks/{…}: only GET /tasks exists, not GET /tasks/{id}
    message = by(wiring(web_project(js)), "error")[0]["message"]
    assert "GET /tasks/{…}" in message and "dynamic segment matches only a path parameter" in message


def test_projects_without_a_browser_ui_have_no_wiring_findings():
    assert wiring(starter_files("fastapi-tasks")) == []


@pytest.mark.parametrize("profile", [
    pytest.param(item["id"], marks=needs_node) if item["id"] == "fastapi-web" else item["id"]
    for item in generator_service.PROFILES
])
def test_every_advertised_starter_passes_every_gate(profile):
    from backend.services.project_context import routes

    files = starter_files(profile)
    scope = {"features": [{"routes": sorted(routes(files))}], "acceptance_checks": []}
    assert generation_findings.errors(generation_findings.collect(files, scope)) == []


# ---- JavaScript checking fails closed -------------------------------------------------------------------


@pytest.fixture
def no_node(monkeypatch):
    import shutil

    real = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name, *a, **kw: None if name == "node" else real(name, *a, **kw))


def test_missing_node_is_never_a_pass(no_node):
    with pytest.raises(generator_service.JavaScriptNotChecked):
        generator_service.check_javascript("web/assets/app.js", "const a = 1;")
    with pytest.raises(ValueError, match="JavaScript not checked: node missing"):
        generator_service.validate_files({"web/assets/app.js": "const a = 1;"})
    items = generation_findings.collect(web_project(GOOD_JS))
    assert [(i["stage"], i["rule"], i["message"]) for i in generation_findings.errors(items)] == [
        ("javascript", "node-missing", "JavaScript not checked: node missing")
    ]
    assert generation_findings.repairable(items) == []  # a model retry cannot install node


def test_platform_and_compose_images_provide_node():
    """Production runs kubernetes/platform/Containerfile (cloudbuild, rollout_platform); compose runs Dockerfile."""
    node = re.compile(
        r"^FROM docker\.io/library/node:\d+[\w.-]*@sha256:[a-f0-9]{64} AS javascript$.*"
        r"^COPY --from=javascript /usr/local/bin/node /usr/local/bin/node$",
        re.M | re.S,
    )
    for recipe in ["kubernetes/platform/Containerfile", "Dockerfile"]:
        assert node.search((ROOT / recipe).read_text()), recipe
    assert "-f kubernetes/platform/Containerfile" in (ROOT / "deploy/gcp/cloudbuild.yaml").read_text()
    assert '"kubernetes/platform/Containerfile"' in (ROOT / "scripts/rollout_platform.py").read_text()
    platform = (ROOT / "kubernetes/platform/platform.yaml").read_text()
    assert re.search(r"- name: api\n(?:.*\n){0,3}\s+image: PLATFORM_IMAGE", platform)


# ---- Persisted findings, the approval gate and the review page ---------------------------------------------


@pytest.fixture
def template_mode(monkeypatch):
    monkeypatch.setattr(settings(), "generation_mode", "template")
    monkeypatch.setattr("backend.api.deadcode.schedule", lambda *a: None)


def session():
    return contextmanager(app.dependency_overrides[get_db])()


@needs_node
def test_generation_persists_findings_for_the_saved_hash(client, template_mode):
    result = generate(client, {"project_name": "web-app", "prompt": "A browser greeting app", "template": "fastapi-web"})
    assert result.status_code == 201 and result.json()["job_status"] == "awaiting_approval"
    output = result.json()
    with session() as db:
        rows = list(db.scalars(select(ArtifactCheck).where(ArtifactCheck.kind == "generation_findings")))
    assert [(row.project_id, row.content_hash, row.result["origin"]) for row in rows] == [
        (output["project_id"], output["content_hash"], "generation")
    ]
    review = client.get(f"/api/projects/{output['project_id']}/review", headers=AUTH).json()
    assert review["findings"]["id"] == rows[0].id and review["project"]["approval_blocked"] is False


def test_persisted_error_findings_block_approval_until_the_source_changes(client, template_mode, monkeypatch):
    real = generation_findings.collect

    def with_contract_error(files, scope=None, **kwargs):
        return real(files, scope, **kwargs) + [
            generation_findings.finding("contract", "error", "POST /tasks: approved response fields ['id'] are not "
                                        "defined in app/main.py", "app/main.py")]

    monkeypatch.setattr(generation_findings, "collect", with_contract_error)
    result = generate(client, {"project_name": "tasks-app", "prompt": "Create a task API", "template": "fastapi-tasks"})
    monkeypatch.setattr(generation_findings, "collect", real)  # a fresh recompute would pass: the record must count
    output = result.json()
    assert output["job_status"] == "review_blocked"
    assert output["job_message"].startswith("Review blocked: 1 error finding(s) block approval: contract: POST /tasks")
    pid, version = output["project_id"], output["content_hash"]
    refused = client.post(f"/api/projects/{pid}/approve", json={"content_hash": version}, headers=AUTH)
    assert refused.status_code == 409
    assert f"Content hash {version} has unresolved error findings" in refused.json()["detail"]
    assert "[contract] app/main.py: POST /tasks" in refused.json()["detail"]
    review = client.get(f"/api/projects/{pid}/review", headers=AUTH).json()
    assert review["project"]["approval_blocked"] is True and review["findings"]["blocking"] == 1
    with session() as db:
        assert db.scalar(select(ApprovalRecord).where(ApprovalRecord.subject_type == "project_source")) is None
        project = db.get(Project, pid)
        project.files = {**project.files, "README.md": project.files["README.md"] + "\nReviewed.\n"}
        db.commit()
        changed = content_hash(project.files)
    # A new hash gets its own findings (recomputed, clean): approval is allowed again.
    assert client.post(f"/api/projects/{pid}/approve", json={"content_hash": changed}, headers=AUTH).status_code == 200


def test_ui_calling_a_missing_route_blocks_approval(client, template_mode):
    output = generate(client, {"project_name": "web-app", "prompt": "A browser greeting app",
                               "template": "fastapi-web"}).json()
    with session() as db:
        project = db.get(Project, output["project_id"])
        project.files = {**project.files, "web/assets/app.js": project.files["web/assets/app.js"].replace(
            '"/api/greet"', '"/api/hello"')}
        db.commit()
        version = content_hash(project.files)
    refused = client.post(f"/api/projects/{output['project_id']}/approve", json={"content_hash": version}, headers=AUTH)
    assert refused.status_code == 409
    assert "[wiring] web/assets/app.js line 10: UI calls POST /api/hello" in refused.json()["detail"]


def test_web_generation_without_node_is_review_blocked(client, template_mode, no_node):
    result = generate(client, {"project_name": "web-app", "prompt": "A browser greeting app", "template": "fastapi-web"})
    output = result.json()
    assert output["job_status"] == "review_blocked" and "JavaScript not checked: node missing" in output["job_message"]
    with session() as db:
        assert db.get(GenerationJob, db.scalar(select(GenerationJob.id))).status == "review_blocked"
    refused = client.post(f"/api/projects/{output['project_id']}/approve", json={"content_hash": output["content_hash"]},
                          headers=AUTH)
    assert refused.status_code == 409 and "node missing" in refused.json()["detail"]


# ---- Scope plans: always required, single use --------------------------------------------------------------


REQUEST = {"project_name": "tasks-app", "prompt": "Create a task API", "template": "fastapi-tasks"}


def test_generation_requires_an_approved_plan_in_template_mode(client, template_mode):
    refused = client.post("/api/generation-jobs", json=REQUEST, headers=AUTH)
    assert refused.status_code == 409 and "approve an app scope" in refused.json()["detail"]


def test_a_plan_is_consumed_by_exactly_one_job(client, template_mode):
    approved = plan(client, REQUEST)
    assert client.post("/api/generation-jobs", json=approved, headers=AUTH).status_code == 202
    reused = client.post("/api/generation-jobs", json=approved, headers=AUTH)
    assert reused.status_code == 409 and "single-use" in reused.json()["detail"]
    with session() as db:
        records = list(db.scalars(select(ApprovalRecord).where(ApprovalRecord.subject_type == "generation_plan")))
        jobs = list(db.scalars(select(GenerationJob)))
    assert [(r.subject_id, r.use_key) for r in records] == [(approved["plan_id"], "generation_plan:" + approved["plan_id"])]
    assert len(records[0].content_hash) == 64 and records[0].approver
    assert len(jobs) == 1


def test_a_refused_submission_does_not_consume_the_plan(client, template_mode, monkeypatch):
    from fastapi import HTTPException

    approved = plan(client, REQUEST)

    def full(body, db, **kwargs):
        raise HTTPException(429, "Generation queue is full; try again later")

    monkeypatch.setattr("backend.services.job_service.submit", full)
    assert client.post("/api/generation-jobs", json=approved, headers=AUTH).status_code == 429
    monkeypatch.undo()
    monkeypatch.setattr(settings(), "generation_mode", "template")
    assert client.post("/api/generation-jobs", json=approved, headers=AUTH).status_code == 202


def test_the_worker_refuses_a_plan_no_job_consumed(client, template_mode):
    from fastapi import HTTPException

    from backend.api.generator import generation
    from backend.schemas.requests import GenerateRequest

    approved = plan(client, REQUEST)
    with session() as db:
        with pytest.raises(HTTPException) as error:
            generation(GenerateRequest(**approved), db)
    assert error.value.status_code == 409 and "not submitted through a generation job" in error.value.detail


# ---- Retired endpoint and one list of profiles -------------------------------------------------------------


def test_synchronous_generate_is_gone_and_points_to_the_job_api(client):
    response = client.post("/api/generate", json=REQUEST, headers=AUTH)
    assert response.status_code == 410 and "/api/generation-jobs" in response.json()["detail"]
    with session() as db:
        assert list(db.scalars(select(Project))) == []


def test_capabilities_list_every_real_starter_and_the_ui_offers_exactly_those(client):
    advertised = [item["id"] for item in client.get("/api/generation-capabilities", headers=AUTH).json()["profiles"]]
    assert advertised == ["fastapi-web", "fastapi-tasks", "fastapi-notes", "fastapi-hello"]
    assert set(advertised) == {path.name for path in (ROOT / "templates").iterdir() if (path / "app/main.py").is_file()}
    assert set(advertised) <= set(generator_service.TEMPLATES)
    source = (ROOT / "frontend/views/2_AI_Generator.py").read_text()
    # The page takes the list from the backend instead of keeping its own copy.
    assert '["fastapi-web", "fastapi-tasks", "fastapi-notes", "fastapi-hello"]' not in source
    assert 'profiles = {item["id"]: item for item in (capabilities or {}).get("profiles", [])}' in source


# ---- Runtime validation after a code fix -------------------------------------------------------------------


@pytest.fixture
def fixable(client, template_mode, monkeypatch):
    calls = []

    def fake_runtime(files):
        calls.append(content_hash(files))
        return {"status": "passed", "executor": "kubernetes", "detail": "test double"}

    monkeypatch.setattr("backend.services.artifact_validation.validate_runtime", fake_runtime)
    output = generate(client, {"project_name": "fix-app", "prompt": "Create a task API", "template": "fastapi-tasks"}).json()
    before = output["files"]["README.md"]
    after = before + "\nFixed after review.\n"
    proposal = {"file_path": "README.md", "before": before, "after": after, "diff": "d", "explanation": "e",
                "verification": ["v"], "content_hash": content_hash({"README.md": after})}
    monkeypatch.setattr("backend.api.diagnostics.diagnose",
                        lambda log, past_incidents=(): {"summary": "Docs", "evidence": [], "references": []})
    monkeypatch.setattr("backend.api.diagnostics.suggest", lambda *a: proposal)
    diagnosis = client.post("/api/fixes/suggest", json={"log": "README is missing a note", "project_id": output["project_id"],
                                                       "file_path": "README.md", "before": before}, headers=AUTH).json()
    return output, diagnosis["diagnosis_id"], proposal, calls


def apply(client, diagnosis_id, proposal):
    return client.post(f"/api/fixes/{diagnosis_id}/apply", json={"content_hash": proposal["content_hash"]}, headers=AUTH)


def runtime_checks(pid):
    with session() as db:
        return [(row.content_hash, row.result["status"], row.result.get("trigger"))
                for row in db.scalars(select(ArtifactCheck).where(ArtifactCheck.project_id == pid,
                                                                  ArtifactCheck.kind == "runtime"))]


def test_a_fix_to_approved_source_is_runtime_validated_for_the_new_hash(client, fixable):
    output, diagnosis_id, proposal, calls = fixable
    pid = output["project_id"]
    assert client.post(f"/api/projects/{pid}/approve", json={"content_hash": output["content_hash"]},
                       headers=AUTH).status_code == 200
    applied = apply(client, diagnosis_id, proposal)
    assert applied.status_code == 200
    new = applied.json()["content_hash"]
    assert new != output["content_hash"] and calls == [new]
    assert applied.json()["runtime"]["status"] == "passed" and applied.json()["findings"]["blocking"] == 0
    assert runtime_checks(pid) == [(new, "passed", "code_fix")]
    review = client.get(f"/api/projects/{pid}/review", headers=AUTH).json()
    assert review["project"]["approved"] is False  # the new hash still needs an operator's approval


def test_a_fix_to_never_approved_source_is_not_executed(client, fixable):
    output, diagnosis_id, proposal, calls = fixable
    applied = apply(client, diagnosis_id, proposal)
    assert applied.status_code == 200 and calls == []
    assert applied.json()["runtime"]["status"] == "not_run"
    assert "never approved by an operator" in applied.json()["runtime"]["detail"]
    assert runtime_checks(output["project_id"]) == [(applied.json()["content_hash"], "not_run", "code_fix")]


def test_a_fix_that_leaves_error_findings_is_not_executed(client, fixable, monkeypatch):
    output, diagnosis_id, proposal, calls = fixable
    assert client.post(f"/api/projects/{output['project_id']}/approve", json={"content_hash": output["content_hash"]},
                       headers=AUTH).status_code == 200
    real = generation_findings.collect
    monkeypatch.setattr(generation_findings, "collect", lambda *a, **kw: real(*a, **kw) + [
        generation_findings.finding("wiring", "error", "UI calls GET /gone but app/main.py defines no matching route")])
    applied = apply(client, diagnosis_id, proposal)
    assert calls == [] and applied.json()["runtime"]["status"] == "not_run"
    assert "UI calls GET /gone" in applied.json()["runtime"]["detail"]


def test_findings_record_is_json_serialisable_and_names_its_hash(client, template_mode):
    output = generate(client, REQUEST).json()
    with session() as db:
        row = generation_findings.stored(db, db.get(Project, output["project_id"]))
    assert row.result["content_hash"] == output["content_hash"]
    json.dumps(row.result)
