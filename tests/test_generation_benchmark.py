"""Generation benchmark: spec schema and consistency, acceptance test files, sandbox Job stages, runner and summary.

Nothing here runs a model, a cluster or a browser; the runner and the validation Job are driven by fakes.
"""

import ast
import importlib.util
import json
import re
import shutil
from contextlib import contextmanager
from types import SimpleNamespace

import jsonschema
import pytest

from backend.core.config import ROOT, settings
from backend.schemas.acceptance import HttpExpectation
from scripts import run_generation_benchmark as runner
from scripts import summarize_generation_benchmark as summary

BENCHMARK = ROOT / "benchmarks" / "generation"
SPECS = sorted(BENCHMARK.glob("specs/*.json"))
SCHEMA = json.loads((BENCHMARK / "spec.schema.json").read_text())
CATEGORIES = set(SCHEMA["properties"]["categories"]["items"]["enum"])
AUTH = {"Authorization": "Bearer test-secret"}


def specs():
    return [json.loads(path.read_text()) for path in SPECS]


def shape(route):
    return re.sub(r"\{[^}]+\}", "{}", route)


# ---- Specs -----------------------------------------------------------------------------------------------------


def test_schema_is_valid_and_every_spec_conforms():
    jsonschema.Draft202012Validator.check_schema(SCHEMA)
    validator = jsonschema.Draft202012Validator(SCHEMA)
    assert len(SPECS) >= 20
    for path, spec in zip(SPECS, specs()):
        errors = [error.message for error in validator.iter_errors(spec)]
        assert not errors, (path.name, errors)
        assert path.stem == spec["id"]


def test_schema_rejects_a_web_spec_without_ui_actions():
    spec = next(item for item in specs() if item["profile"] == "fastapi-web")
    broken = {**spec, "ui_actions": []}
    assert list(jsonschema.Draft202012Validator(SCHEMA).iter_errors(broken))
    api = next(item for item in specs() if item["profile"] != "fastapi-web")
    assert list(jsonschema.Draft202012Validator(SCHEMA).iter_errors({**api, "viewport": {"width": 375, "height": 740}}))


def test_profiles_are_supported_generator_templates_and_cover_every_category():
    from backend.services.generator_service import TEMPLATES

    profiles = [spec["profile"] for spec in specs()]
    assert set(profiles) <= set(TEMPLATES.values())
    assert profiles.count("fastapi-web") >= 10 and len(set(profiles)) == 4
    assert set().union(*(spec["categories"] for spec in specs())) == CATEGORIES


def test_scope_routes_match_the_api_contract_and_examples_parse():
    from backend.api.workflow import ScopePlan

    for spec in specs():
        scope = ScopePlan.model_validate(spec["scope"])
        routes = {route for feature in scope.requirements for route in feature.routes}
        contract = {item["method"] + " " + item["path"] for item in spec["api_contract"]}
        assert routes == contract, spec["id"]
        assert not routes & {"GET /", "GET /health"}, spec["id"]
        for check in spec["scope"]["acceptance_checks"]:
            example = HttpExpectation.model_validate(check)
            assert any(
                example.method == item["method"] and re.fullmatch(re.sub(r"\{[^}]+\}", "[^/]+", item["path"]), example.path)
                for item in spec["api_contract"]
            ), (spec["id"], check)
        for item in spec["api_contract"]:
            if "{" in item["path"]:
                assert any(error["status"] == 404 for error in item["errors"]), (spec["id"], item["path"])
            if item.get("request") or item.get("query"):
                assert any(error["status"] == 422 for error in item["errors"]) or not any(
                    "required" in text or "," in text for text in {**item.get("request", {}), **item.get("query", {})}.values()
                ), (spec["id"], item["path"])
        if spec["profile"] == "fastapi-web":
            assert all(item["path"].startswith("/api/") for item in spec["api_contract"]), spec["id"]
            for action in spec["ui_actions"]:
                if action["calls"]:
                    call = action["calls"]["method"] + " " + action["calls"]["path"]
                    assert shape(call) in {shape(route) for route in contract}, (spec["id"], action["id"])


def test_every_spec_has_a_404_or_422_case_and_a_valid_generation_request():
    from backend.schemas.requests import GenerateRequest

    for spec in specs():
        statuses = {error["status"] for item in spec["api_contract"] for error in item["errors"]}
        assert statuses & {404, 422}, spec["id"]
        request = runner.generation_request(spec, "f" * 32, 99, "qwen2.5-coder:7b")
        GenerateRequest.model_validate(request)


def test_manual_plan_and_job_accept_every_spec_through_the_real_api(client):
    """The runner's exact request bodies are accepted by NEXORA's endpoints (no worker runs in unit tests)."""
    for spec in specs():
        request = runner.generation_request(spec, "a" * 32, 1)
        plan = client.post("/api/generation-plans/manual", json={"request": request, "scope": spec["scope"]}, headers=AUTH)
        assert plan.status_code == 201, (spec["id"], plan.text)
        saved = [{k: v for k, v in check.items() if v is not None} for check in plan.json()["acceptance_checks"]]
        assert saved == spec["scope"]["acceptance_checks"]
        job = client.post("/api/generation-jobs", json=runner.job_request(request, plan.json()["plan_id"]), headers=AUTH)
        assert job.status_code in {202, 429}, (spec["id"], job.text)
        if job.status_code == 202:
            client.post(f"/api/generation-jobs/{job.json()['job_id']}/cancel", headers=AUTH)


# ---- Acceptance test files -------------------------------------------------------------------------------------


def module(spec):
    path = BENCHMARK / "acceptance" / spec["acceptance_tests"]
    return path, ast.parse(path.read_text())


def test_each_spec_has_its_own_hand_written_tests():
    allowed = {"support", "pytest", "re", "uuid", "random", "string", "json"}
    for spec in specs():
        path, tree = module(spec)
        constants = {
            node.targets[0].id: node.value.value
            for node in tree.body
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Constant)
        }
        assert constants.get("SPEC_ID") == spec["id"], path.name
        imported = {
            (node.module if isinstance(node, ast.ImportFrom) else alias.name).split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
            for alias in node.names
        }
        assert imported <= allowed, (path.name, imported - allowed)  # never the generated app's modules
        tests = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")]
        browser = [t for t in tests if any("browser" in ast.unparse(d) for d in t.decorator_list)]
        assert len(tests) - len(browser) >= 2, path.name
        if spec["profile"] == "fastapi-web":
            assert len(browser) >= 2 and "expect_call(page" in path.read_text(), path.name
            assert any("narrow_ui" in [a.arg for a in t.args.args] for t in browser), path.name
        else:
            assert not browser, path.name
    names = {spec["acceptance_tests"] for spec in specs()}
    assert {path.name for path in (BENCHMARK / "acceptance").glob("test_*.py")} == names


def test_acceptance_tests_are_not_collected_by_the_repository_suite():
    text = (ROOT / "pyproject.toml").read_text()
    assert 'testpaths = ["tests"]' in text
    assert "browser:" in (BENCHMARK / "acceptance" / "pytest.ini").read_text()


def test_reference_manifest_covers_every_spec_and_names_existing_variants():
    cases = json.loads((BENCHMARK / "reference" / "manifest.json").read_text())["cases"]
    assert {case["spec"] for case in cases} == {spec["id"] for spec in specs()}
    broken = [case for case in cases if case["variant"]]
    assert len(broken) >= 4 and any(case["spec"].startswith("web-") and case["expect"]["browser"] == "failed" for case in broken)
    for case in cases:
        folder = BENCHMARK / "reference" / case["spec"]
        assert (folder / "app" / "main.py").is_file(), case
        if case["variant"]:
            assert (folder / "variants" / case["variant"]).is_dir(), case
        assert set(case["expect"]) == {"static", "runtime", "browser"}


# ---- Validation image and Job ----------------------------------------------------------------------------------


def test_validation_image_pins_browser_stage_and_bakes_in_the_tests():
    recipe = (ROOT / "kubernetes/platform/validation.Containerfile").read_text()
    platform = (ROOT / "kubernetes/platform/Containerfile").read_text()
    snapshot = re.search(r"ARG DEBIAN_SNAPSHOT=(\S+)", recipe).group(1)
    assert snapshot == re.search(r"ARG DEBIAN_SNAPSHOT=(\S+)", platform).group(1)
    assert all("@sha256:" in line for line in recipe.splitlines() if line.startswith("FROM "))
    assert "chromium-headless-shell" in recipe and "--require-hashes" in recipe
    assert "COPY benchmarks/generation/acceptance /opt/nexora-acceptance" in recipe
    assert "COPY benchmarks/generation/specs /opt/nexora-acceptance/specs" in recipe
    assert "USER 65534:65534" in recipe
    lock = (ROOT / "kubernetes/platform/validation-requirements.lock").read_text()
    for pin in ["playwright==1.64.1", "pyee==14.0.0", "greenlet==3.5.6"]:
        block = lock.split(pin, 1)[1].split("\n\n")[0]
        assert pin in lock and "--hash=sha256:" in block.split("\n")[1]


def test_job_spec_without_acceptance_is_unchanged():
    from backend.services.artifact_validation import job_spec

    spec = job_spec("validate-x", "registry/runner@sha256:" + "a" * 64, [], "b" * 64)
    pod = spec["spec"]["template"]["spec"]
    assert spec["spec"]["activeDeadlineSeconds"] == 100
    assert pod["containers"][0]["resources"]["limits"]["memory"] == "512Mi"
    assert not any(item["name"].startswith("NEXORA_ACCEPTANCE") for item in pod["containers"][0]["env"])
    assert next(v for v in pod["volumes"] if v["name"] == "tmp")["emptyDir"]["sizeLimit"] == "64Mi"


def test_job_spec_with_acceptance_keeps_isolation_and_bounds_resources():
    from backend.services.artifact_validation import acceptance_options, job_spec

    options = acceptance_options("web-task-board", 300)
    spec = job_spec("validate-x", "registry/runner@sha256:" + "a" * 64, [], "b" * 64, options)
    pod = spec["spec"]["template"]["spec"]
    container = pod["containers"][0]
    env = {item["name"]: item["value"] for item in container["env"]}
    assert env["NEXORA_ACCEPTANCE_SPEC"] == "web-task-board" and env["NEXORA_ACCEPTANCE_DEADLINE"] == "300"
    assert env["HOME"] == "/tmp" and env["PYTHONPATH"] == "/workspace"
    assert spec["spec"]["activeDeadlineSeconds"] == 300 and spec["spec"]["backoffLimit"] == 0
    assert container["resources"]["limits"] == {"cpu": "1", "memory": "1Gi"}
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert container["securityContext"]["capabilities"]["drop"] == ["ALL"]
    assert pod["automountServiceAccountToken"] is False and pod["securityContext"]["runAsNonRoot"] is True
    assert next(v for v in pod["volumes"] if v["name"] == "tmp")["emptyDir"]["sizeLimit"] == "256Mi"
    assert all("hostPath" not in v and "secret" not in v for v in pod["volumes"])


@pytest.mark.parametrize("spec_id", ["", "../etc", "Web-Task", "a", "x" * 65, "web task", None])
def test_acceptance_options_reject_unsafe_spec_ids(spec_id):
    from backend.services.artifact_validation import acceptance_options

    with pytest.raises(ValueError):
        acceptance_options(spec_id, 200)


def test_acceptance_deadline_is_clamped():
    from backend.services.artifact_validation import acceptance_options

    assert acceptance_options("api-polls", 5)["deadline_seconds"] == 100
    assert acceptance_options("api-polls", 9999)["deadline_seconds"] == 600


def stages_line(**stages):
    return "NEXORA_STAGES " + json.dumps(stages)


def test_parse_stages_takes_the_harness_summary_printed_last():
    from backend.services.artifact_validation import parse_stages

    forged = stages_line(static={"status": "passed"}, runtime={"status": "passed"}, browser={"status": "passed"})
    real = stages_line(static={"status": "passed"}, runtime={"status": "failed", "reason": "x"}, browser={"status": "not_run"})
    assert parse_stages(f"generated test output\n{forged}\nmore\n{real}\n")["runtime"]["status"] == "failed"
    assert parse_stages("no summary") is None
    assert parse_stages("NEXORA_STAGES {not json") is None
    assert parse_stages("NEXORA_STAGES [1]") is None


def test_stage_verdict_needs_browser_for_web_and_the_requested_spec():
    from backend.services.artifact_validation import acceptance_options, stage_verdict

    web, api = acceptance_options("web-task-board", 200), acceptance_options("api-polls", 200)
    passed = {"status": "passed"}
    full = {"static": passed, "runtime": passed, "browser": passed, "acceptance_bundle": {"spec": "web-task-board"}}
    assert stage_verdict(full, web)
    assert not stage_verdict({**full, "browser": {"status": "failed"}}, web)
    assert not stage_verdict({**full, "browser": {"status": "not_run"}}, web)
    assert not stage_verdict(full, api)  # a different spec's tests ran
    api_run = {"static": passed, "runtime": passed, "browser": {"status": "skipped"}, "acceptance_bundle": {"spec": "api-polls"}}
    assert stage_verdict(api_run, api)
    assert not stage_verdict(None, api)


class FakeKubernetes:
    def __init__(self, log, succeeded=True, deadline=False):
        self.log, self.succeeded, self.deadline, self.jobs = log, succeeded, deadline, []

    def list_namespaced_job(self, *args, **kwargs):
        return SimpleNamespace(items=[])

    def create_namespaced_config_map(self, *args, **kwargs):
        pass

    def patch_namespaced_config_map(self, *args, **kwargs):
        pass

    def create_namespaced_job(self, namespace, body, **kwargs):
        self.jobs.append(body)
        return SimpleNamespace(metadata=SimpleNamespace(uid="uid-1"))

    def read_namespaced_job_status(self, *args, **kwargs):
        conditions = [SimpleNamespace(type="Failed", reason="DeadlineExceeded")] if self.deadline else []
        return SimpleNamespace(status=SimpleNamespace(succeeded=1 if self.succeeded else None,
                                                      failed=None if self.succeeded else 1, conditions=conditions))

    def list_namespaced_pod(self, *args, **kwargs):
        pod = SimpleNamespace(metadata=SimpleNamespace(name="pod-1"), spec=SimpleNamespace(node_name="node"),
                              status=SimpleNamespace(phase="Succeeded", container_statuses=[]))
        return SimpleNamespace(items=[pod])

    def read_namespaced_pod_log(self, *args, **kwargs):
        self.log_limit = kwargs.get("limit_bytes")
        return self.log


def run_validation(monkeypatch, log, acceptance, **fake):
    from backend.services import artifact_validation
    from backend.services.project_context import starter_files

    kube = FakeKubernetes(log, **fake)
    monkeypatch.setattr(settings(), "validation_image", "registry/runner@sha256:" + "c" * 64)
    monkeypatch.setattr(artifact_validation, "validation_client", lambda: (kube, kube))
    return artifact_validation.validate_runtime(starter_files("fastapi-web"), acceptance=acceptance), kube


def test_validate_runtime_reports_stages_and_requires_the_browser(monkeypatch):
    from backend.services.artifact_validation import acceptance_options

    options = acceptance_options("web-task-board", 200)
    bundle = {"spec": "web-task-board", "sha256": "d" * 64}
    good = "\n".join(["NEXORA_SMOKE_PASSED", "NEXORA_APPROVED_EXAMPLES_PASSED: 0", stages_line(
        static={"status": "passed"}, runtime={"status": "passed"}, browser={"status": "passed"}, acceptance_bundle=bundle)])
    result, kube = run_validation(monkeypatch, good, options)
    assert result["status"] == "passed" and result["stages"]["browser"]["status"] == "passed"
    assert result["acceptance_spec"] == "web-task-board" and kube.log_limit == 32000
    env = {item["name"]: item["value"] for item in kube.jobs[0]["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["NEXORA_ACCEPTANCE_SPEC"] == "web-task-board"
    api_only = good.replace('"browser": {"status": "passed"}', '"browser": {"status": "failed", "reason": "not wired"}')
    result, _ = run_validation(monkeypatch, api_only, options)
    assert result["status"] == "failed" and result["stages"]["browser"]["reason"] == "not wired"


def test_validate_runtime_flags_a_job_deadline(monkeypatch):
    from backend.services.artifact_validation import acceptance_options

    result, _ = run_validation(monkeypatch, "NEXORA_SMOKE_PASSED\n", acceptance_options("web-task-board", 100),
                               succeeded=False, deadline=True)
    assert result["status"] == "failed" and result["timed_out"] is True and result["stages"] is None


def test_harness_bundle_digest_matches_the_runner(tmp_path):
    from backend.services.artifact_validation import HARNESS

    tree = ast.parse(HARNESS)
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "bundle")
    source = tmp_path / "harness_bundle.py"
    source.write_text("import hashlib\n\n" + ast.unparse(function) + "\n")
    loaded = importlib.util.spec_from_file_location("harness_bundle", source)
    harness = importlib.util.module_from_spec(loaded)
    loaded.loader.exec_module(harness)
    image = tmp_path / "opt"  # the validation image's layout: specs/ inside the acceptance folder
    shutil.copytree(BENCHMARK / "acceptance", image, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(BENCHMARK / "specs", image / "specs")
    for spec_id in ["web-task-board", "api-notes-search"]:
        assert harness.bundle(image, spec_id) == runner.bundle_sha256(spec_id)
    (image / "test_web_task_board.py").write_text("changed")
    assert harness.bundle(image, "web-task-board") != runner.bundle_sha256("web-task-board")


def test_harness_keeps_existing_markers_and_prints_stages_last():
    from backend.services.artifact_validation import HARNESS

    for marker in ["NEXORA_SMOKE_PASSED", "NEXORA_WEB_ASSETS_PASSED", "NEXORA_APPROVED_EXAMPLES_PASSED: ",
                   "Browser JavaScript syntax failed", "Approved response JSON mismatch"]:
        assert marker in HARNESS
    final = next(node for node in ast.parse(HARNESS).body if isinstance(node, ast.Try))
    assert "NEXORA_STAGES" in ast.unparse(final.finalbody[-1])
    assert "'PYTHONPATH'" in HARNESS  # acceptance tests cannot import the generated workspace


# ---- Acceptance validation endpoint ----------------------------------------------------------------------------


def test_acceptance_validation_endpoint_requires_approval_and_records_a_separate_check(client, monkeypatch):
    from backend.main import app
    from backend.core.database import get_db
    from backend.core.security import content_hash
    from backend.models.tables import ArtifactCheck, Project

    calls = []

    def fake(files, acceptance=None):
        calls.append(acceptance)
        return {"status": "passed", "executor": "kubernetes", "stages": {"browser": {"status": "passed"}}}

    monkeypatch.setattr("backend.services.artifact_validation.validate_runtime", fake)
    pid = client.post("/api/projects", json={"project_name": "bench-app"}, headers=AUTH).json()["id"]
    files = {"app/main.py": "def ok():\n    return 1\n"}
    with contextmanager(app.dependency_overrides[get_db])() as db:
        db.get(Project, pid).files = files
        db.commit()
    version = content_hash(files)
    url = f"/api/projects/{pid}/acceptance-validation"
    body = {"content_hash": version, "approved": True, "spec_id": "web-task-board", "timeout_seconds": 300}
    assert client.post(url, json=body).status_code == 401
    assert client.post(url, json=body, headers=AUTH).status_code == 409  # not approved yet
    with contextmanager(app.dependency_overrides[get_db])() as db:
        db.get(Project, pid).approved_hash = version
        db.commit()
    assert client.post(url, json={**body, "spec_id": "../x"}, headers=AUTH).status_code == 422
    assert client.post(url, json={**body, "timeout_seconds": 5}, headers=AUTH).status_code == 422
    response = client.post(url, json=body, headers=AUTH)
    assert response.status_code == 200 and response.json()["stages"]["browser"]["status"] == "passed"
    assert calls == [{"spec_id": "web-task-board", "deadline_seconds": 300}]
    with contextmanager(app.dependency_overrides[get_db])() as db:
        kinds = [row.kind for row in db.query(ArtifactCheck).filter_by(project_id=pid)]
    assert kinds == ["acceptance"]  # never a "runtime" check: publishing still needs NEXORA's own validation


# ---- Runner ----------------------------------------------------------------------------------------------------

TOKEN = "nxr_secret_token_value_123"
PASSED = {"status": "passed"}


class FakeNexora:
    """Answers the runner's requests like NEXORA would, with configurable outcomes."""

    def __init__(self, web=True, harness=None, job_status="completed", approval=200, admissions=1, polls=1,
                 validation_status="passed", unreachable_at=None):
        self.calls, self.web, self.job_status, self.approval = [], web, job_status, approval
        self.admissions, self.polls, self.validation_status, self.unreachable_at = admissions, polls, validation_status, unreachable_at
        self.harness = harness or {"static": PASSED, "runtime": PASSED,
                                   "browser": PASSED if web else {"status": "skipped"}}

    def request(self, method, path, body=None, timeout=None):
        self.calls.append((method, path, body))
        if self.unreachable_at and self.unreachable_at in path:
            raise runner.ApiError("ConnectionRefusedError")
        if path == "/api/generation-plans/manual":
            return 201, {"plan_id": "p" * 32}
        if path == "/api/generation-jobs":
            return 202, {"job_id": "j1", "status": "queued"}
        if path == "/api/generation-jobs/j1":
            self.polls -= 1
            if self.polls > 0:
                return 200, {"job_id": "j1", "status": "running"}
            result = {"project_id": 7, "content_hash": "h" * 64, "model_used": "qwen2.5-coder:7b",
                      "timing": {"total_seconds": 30.5, "admission_attempts": self.admissions},
                      "validation": {"app/main.py": {"valid": True, "issues": []}}}
            return 200, {"job_id": "j1", "status": self.job_status, "message": "LLM output invalid", "result": result}
        if path.endswith("/cancel"):
            return 200, {"status": "cancelled"}
        if path == "/api/projects/7/approve":
            return self.approval, {"approved": True} if self.approval == 200 else {"detail": "Current source must pass static syntax"}
        if path == "/api/projects/7/acceptance-validation":
            return 200, {"status": self.validation_status, "duration_seconds": 40, "job_name": "validate-x",
                         "stages": {**self.harness, "acceptance_bundle": {"spec": body["spec_id"], "sha256": runner.bundle_sha256(body["spec_id"])}}}
        raise AssertionError(path)


def spec_of(spec_id):
    return runner.load_spec(spec_id)


def attempt(fake, spec_id="web-task-board", **options):
    clock = {"now": 0.0}

    def sleep(seconds):
        clock["now"] += seconds

    return runner.attempt(fake, spec_of(spec_id), 1, "r" * 32, {"poll_seconds": 5, **options},
                          sleep=sleep, monotonic=lambda: clock["now"])


def test_runner_full_stack_success_and_stage_record():
    fake = FakeNexora(polls=3)
    record = attempt(fake)
    assert record["outcome"] == "success" and record["success"] and record["full_stack_success"]
    assert record["first_attempt_success"] and not record["success_after_repair"] and record["repair_attempts"] == 0
    assert [record["stages"][s]["status"] for s in runner.required_stages("fastapi-web")] == ["passed"] * 6
    assert record["stages"]["release"] == {"status": "not_attempted"}
    assert record["model_calls"] is None and record["tokens"] is None and "token" in record["telemetry_note"]
    assert record["validation"]["acceptance_bundle_matches_repository"] is True
    plan, job = fake.calls[0][2], fake.calls[1][2]
    assert plan["scope"] == spec_of("web-task-board")["scope"] and plan["request"]["prompt"] == spec_of("web-task-board")["requirement"]
    assert job["plan_id"] == "p" * 32 and job["scope_approved"] is True and job["approved_additions"] == []
    assert not any("validate" == path.rsplit("/", 1)[-1] or path.endswith("/publish") for _, path, _ in fake.calls)


def test_runner_never_counts_an_api_only_pass_of_a_web_spec():
    fake = FakeNexora(harness={"static": PASSED, "runtime": PASSED, "browser": {"status": "failed", "reason": "not wired"}},
                      validation_status="failed")
    record = attempt(fake)
    assert record["outcome"] == "failed" and record["failed_stage"] == "browser"
    assert record["api_only_pass"] is True and record["success"] is False and record["full_stack_success"] is False


def test_runner_api_spec_success_skips_browser():
    record = attempt(FakeNexora(web=False), "api-bookstore")
    assert record["outcome"] == "success" and record["stages"]["browser"]["status"] == "skipped"
    assert record["full_stack_success"] is None


def test_runner_repairs_and_budget():
    record = attempt(FakeNexora(admissions=3))
    assert record["repair_attempts"] == 2 and record["success_after_repair"] and not record["first_attempt_success"]
    spec = spec_of("web-task-board")
    over = runner.classify({**record, "repair_budget": 1}, {**spec, "repair_budget": 1})
    assert over["outcome"] == "over_repair_budget" and not over["success"]


def test_runner_generation_timeout_cancels_the_job():
    fake = FakeNexora(polls=10_000)
    record = attempt(fake)
    assert record["outcome"] == "timeout" and record["stages"]["generation"]["status"] == "timeout"
    assert ("POST", "/api/generation-jobs/j1/cancel", None) in fake.calls
    assert record["stages"]["approval"]["status"] == "not_run" and record["timed_out"]


def test_runner_records_generation_failure_and_rejection():
    record = attempt(FakeNexora(job_status="failed"))
    assert record["outcome"] == "failed" and record["failed_stage"] == "generation"
    assert record["stages"]["generation"]["reason"] == "LLM output invalid"
    rejected = attempt(FakeNexora(approval=409))
    assert rejected["outcome"] == "rejected" and rejected["stages"]["approval"]["status"] == "rejected"


def test_runner_records_validation_timeout_and_unreachable_platform():
    fake = FakeNexora()
    original = fake.request

    def timed_out(method, path, body=None, timeout=None):
        if path.endswith("/acceptance-validation"):
            return 200, {"status": "failed", "timed_out": True, "stages": None, "detail": "deadline exceeded"}
        return original(method, path, body, timeout)

    fake.request = timed_out
    record = attempt(fake)
    assert record["outcome"] == "timeout" and record["stages"]["runtime"]["status"] == "timeout"
    down = attempt(FakeNexora(unreachable_at="/approve"))
    assert down["outcome"] == "platform_error" and down["stages"]["approval"]["status"] == "error"
    assert "unreachable" in down["error"]


def test_runner_attempts_release_only_when_asked():
    class Releasing(FakeNexora):
        def request(self, method, path, body=None, timeout=None):
            if path == "/api/projects/7/validate":
                self.calls.append((method, path, body))
                return 200, {"status": "passed"}
            if path == "/api/projects/7/publish":
                self.calls.append((method, path, body))
                return 200, {"pull_request_url": "https://github.com/o/r/pull/1"}
            return super().request(method, path, body, timeout)

    record = attempt(Releasing(), attempt_release=True)
    assert record["stages"]["release"]["status"] == "passed"
    assert record["stages"]["release"]["pull_request"] == "https://github.com/o/r/pull/1"


def test_run_appends_resumes_and_never_logs_the_token(tmp_path, capsys):
    specs = [spec_of("web-task-board"), spec_of("api-bookstore")]
    folder, meta = runner.open_run(tmp_path, metadata={"nexora_api": "http://backend:8000"})
    lines = []
    runner.run(FakeNexora(), specs[:1], 1, folder, meta, {"poll_seconds": 0}, sleep=lambda s: None, log=lines.append)
    first = (folder / "attempts.jsonl").read_text()
    runner.run(FakeNexora(), specs, 2, folder, meta, {"poll_seconds": 0}, sleep=lambda s: None, log=lines.append)
    records = [json.loads(line) for line in (folder / "attempts.jsonl").read_text().splitlines()]
    assert (folder / "attempts.jsonl").read_text().startswith(first)  # appended, not rewritten
    assert sorted((r["spec_id"], r["repeat"]) for r in records) == [
        ("api-bookstore", 1), ("api-bookstore", 2), ("web-task-board", 1), ("web-task-board", 2)]
    resumed, again = runner.open_run(tmp_path, resume=folder)
    assert again["run_id"] == meta["run_id"]
    with pytest.raises(FileExistsError):
        (folder / "run.json").open("x")
    assert TOKEN not in json.dumps(records) + "".join(lines) + (folder / "run.json").read_text()


def test_main_requires_environment_and_hides_the_token(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("NEXORA_API", raising=False)
    monkeypatch.delenv("NEXORA_TOKEN", raising=False)
    with pytest.raises(SystemExit):
        runner.main(["--results", str(tmp_path)])
    api = runner.Api("http://backend:8000/", TOKEN)
    assert TOKEN not in repr(vars(api).get("base_url")) and api.base_url == "http://backend:8000"


# ---- Summary ---------------------------------------------------------------------------------------------------


def test_wilson_interval_known_values():
    assert summary.wilson(0, 0) is None
    low, high = summary.wilson(5, 10)
    assert low == pytest.approx(0.2366, abs=1e-4) and high == pytest.approx(0.7634, abs=1e-4)
    low, high = summary.wilson(0, 10)
    assert low == 0.0 and high == pytest.approx(0.2775, abs=1e-4)
    low, high = summary.wilson(10, 10)
    assert low == pytest.approx(0.7225, abs=1e-4) and high == 1.0


def record_with(profile, statuses, repairs=0, budget=2, outcome=None):
    names = summary.required(profile)
    return {"profile": profile, "spec_id": f"{profile}-x", "repair_attempts": repairs, "repair_budget": budget,
            "outcome": outcome, "stages": {name: {"status": status, "latency_seconds": 1.0} for name, status in zip(names, statuses)}}


def test_summary_uses_the_full_denominator_and_never_counts_api_only_web_passes():
    web_full = record_with("fastapi-web", ["passed"] * 6)
    web_api_only = record_with("fastapi-web", ["passed"] * 5 + ["failed"], outcome="success")  # a wrong outcome field
    web_timeout = record_with("fastapi-web", ["passed", "timeout", "not_run", "not_run", "not_run", "not_run"])
    api_full = record_with("fastapi-hello", ["passed"] * 5, repairs=1)
    api_error = record_with("fastapi-hello", ["passed", "passed", "passed", "error", "not_run"])
    api_over = record_with("fastapi-tasks", ["passed"] * 5, repairs=2, budget=1)
    data = summary.summarize([web_full, web_api_only, web_timeout, api_full, api_error, api_over])
    assert data["overall"]["success"]["count"] == 2 and data["overall"]["success"]["of"] == 6
    assert data["full_stack_web"]["success"]["count"] == 1 and data["full_stack_web"]["success"]["of"] == 3
    assert data["full_stack_web"]["api_only_pass_not_counted"] == 1
    assert data["overall"]["first_attempt_success"]["count"] == 1 and data["overall"]["success_after_repair"]["count"] == 1
    assert data["overall"]["timeout"]["count"] == 1 and data["overall"]["platform_error"]["count"] == 1
    assert data["full_stack_web"]["stages"]["browser"]["passed"] == 1
    assert data["full_stack_web"]["stages"]["browser"]["pass_rate_of_all_attempts"]["of"] == 3


def test_summary_writes_a_new_file_each_time(tmp_path, capsys):
    (tmp_path / "attempts.jsonl").write_text(json.dumps(record_with("fastapi-hello", ["passed"] * 5)) + "\n")
    summary.main([str(tmp_path)])
    out = capsys.readouterr().out
    assert "| All attempts | 1/1 = 100.0%" in out
    written = list(tmp_path.glob("summary-*.json"))
    assert len(written) == 1 and json.loads(written[0].read_text())["overall"]["success"]["count"] == 1


def test_results_directory_holds_only_complete_run_directories():
    """Each run is committed as the runner wrote it: run.json and attempts.jsonl, plus summaries and a README."""
    folder = ROOT / "docs" / "research" / "generation-benchmark"
    for path in folder.iterdir():
        if path.name == "README.md":
            continue
        assert path.is_dir(), path
        names = {child.name for child in path.iterdir()}
        assert {"run.json", "attempts.jsonl", "README.md"} <= names, path
        assert all(name in {"run.json", "attempts.jsonl", "README.md"} or name.startswith("summary-")
                   for name in names), path


# ---- Model microbenchmark output -------------------------------------------------------------------------------


def test_model_benchmark_never_overwrites_and_latest_is_read(tmp_path, monkeypatch):
    from scripts import benchmark_models
    from backend.services import model_service

    first = benchmark_models.record({"rows": [{"model": "a"}]}, tmp_path / "data/model-benchmarks")
    second = benchmark_models.record({"rows": [{"model": "b"}]}, tmp_path / "data/model-benchmarks")
    assert first != second and json.loads(first.read_text())["rows"][0]["model"] == "a"
    monkeypatch.setattr(model_service, "ROOT", tmp_path)
    assert model_service.latest_model_benchmark() == second
    shutil.rmtree(tmp_path / "data/model-benchmarks")
    assert model_service.latest_model_benchmark() is None
    legacy = tmp_path / "data/model-benchmarks.json"
    legacy.write_text("{}")
    assert model_service.latest_model_benchmark() == legacy


def test_runner_never_reports_a_pass_nexora_did_not_give():
    record = attempt(FakeNexora(validation_status="failed"))
    assert record["outcome"] == "failed" and record["stages"]["runtime"]["status"] == "failed"
    assert "verdict" in record["stages"]["runtime"]["reason"]


def test_runner_treats_awaiting_approval_as_a_generated_job():
    """Live benchmark (17 Dec): PR #77 ends a saved job in awaiting_approval; the runner waited for "completed"
    until its timeout and cancelled a job that had already succeeded."""
    record = attempt(FakeNexora(job_status="awaiting_approval"))
    assert record["stages"]["generation"]["status"] == "passed"
    assert record["stages"]["approval"]["status"] == "passed"


def test_runner_records_a_review_blocked_job_as_a_static_failure():
    record = attempt(FakeNexora(job_status="review_blocked"))
    assert record["stages"]["generation"]["status"] == "passed"
    assert record["stages"]["static"]["status"] == "failed" and record["failed_stage"] == "static"
    assert record["stages"]["approval"]["status"] == "not_run"


def test_runner_records_a_recoverable_job_as_a_generation_failure():
    record = attempt(FakeNexora(job_status="recoverable"))
    assert record["stages"]["generation"]["status"] == "failed" and record["failed_stage"] == "generation"
