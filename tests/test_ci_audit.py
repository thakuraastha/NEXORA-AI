"""Controlled failures: security gates, CI admission, log redaction, timeout and rollout verification."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
from contextlib import contextmanager

import pytest

from scripts.ci.github_gate import trusted_run, wait_for_ci
from scripts.ci import verify_rollout

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40
IMAGE = "example.com/nexora/platform@sha256:" + "b" * 64


def run_record():
    return {"id": 10, "run_number": 2, "run_attempt": 1, "event": "push", "head_branch": "main",
            "head_sha": SHA, "path": ".github/workflows/ci.yml", "head_repository": {"full_name": "owner/repo"},
            "repository": {"full_name": "owner/repo"}, "status": "completed", "conclusion": "success"}


@pytest.mark.parametrize("field,value", [("event", "pull_request"), ("head_sha", "c" * 40),
    ("head_branch", "other"), ("path", ".github/workflows/other.yml"), ("head_repository", None),
    ("repository", {"full_name": "attacker/repo"})])
def test_cloud_ci_gate_rejects_wrong_provenance(field, value):
    record = run_record()
    record[field] = value
    assert trusted_run({"workflow_runs": [record]}, "owner/repo", SHA) is None


def test_cloud_gate_polls_only_pending_state_and_never_retries_failed_ci():
    record = run_record()
    pending = {**record, "status": "in_progress", "conclusion": None}
    calls = iter([{"workflow_runs": [pending]}, {"workflow_runs": [record]}])
    sleeps = []
    assert wait_for_ci(lambda: next(calls), "owner/repo", SHA, sleep=sleeps.append)["ci_run_id"] == 10
    assert sleeps == [10]
    with pytest.raises(ValueError, match="rejected"):
        wait_for_ci(lambda: {"workflow_runs": [{**record, "conclusion": "failure"}]}, "owner/repo", SHA,
                    sleep=lambda _: pytest.fail("Failed security/test gates must not be retried"))


def test_cloud_gate_times_out_without_matching_ci_and_does_not_retry_network_error():
    ticks = iter([0, 1, 2, 3, 4])
    with pytest.raises(TimeoutError):
        wait_for_ci(lambda: {"workflow_runs": []}, "owner/repo", SHA, timeout=3,
                    monotonic=lambda: next(ticks), sleep=lambda _: None)
    def failed():
        raise OSError("network failure")
    with pytest.raises(OSError):
        wait_for_ci(failed, "owner/repo", SHA, sleep=lambda _: pytest.fail("No blind retry"))


def test_newer_failed_ci_does_not_fall_back_to_old_success():
    a = run_record()
    b = {**a, "id": 11, "run_number": 3, "conclusion": "failure"}
    with pytest.raises(ValueError, match="run 11"):
        wait_for_ci(lambda: {"workflow_runs": [a, b]}, "owner/repo", SHA)


def test_ast_gate_still_rejects_dynamic_execution(tmp_path):
    fixture = tmp_path / "unsafe.py"
    fixture.write_text('exec("print(1)")\n')
    result = subprocess.run([sys.executable, str(ROOT / "scripts/ast_check.py"), str(tmp_path)], capture_output=True, text=True)
    assert result.returncode == 1 and "forbidden exec" in result.stdout


def test_failed_command_is_not_retried_and_evidence_is_redacted(tmp_path):
    counter = tmp_path / "counter"
    source = tmp_path / "failure.py"
    source.write_text("import os,sys\nfrom pathlib import Path\nPath(sys.argv[1]).write_text('one')\nprint(os.environ['AUDIT_SECRET_TOKEN'])\nraise AssertionError('controlled failure')\n")
    token = "ghp_" + "b7C9" * 10
    env = {**os.environ, "CI_EVIDENCE_DIR": str(tmp_path / "evidence"), "AUDIT_SECRET_TOKEN": token}
    command = [sys.executable, str(ROOT / "scripts/ci/run.py"), "--name", "failure", "--timeout", "5", "--",
               sys.executable, str(source), str(counter)]
    result = subprocess.run(command, env=env, text=True, capture_output=True)
    assert result.returncode != 0 and counter.read_text() == "one"
    record = json.loads((tmp_path / "evidence/events.jsonl").read_text())
    assert record["exit_code"] == result.returncode and record["attempts"] == 1
    assert record["category"] == "test_failure"
    logs = "".join(p.read_text() for p in (tmp_path / "evidence").iterdir())
    assert token not in result.stdout + result.stderr + logs
    assert "[REDACTED]" in logs
    assert json.loads((tmp_path / "evidence/failure-diagnosis.json").read_text())["log"]


def test_silent_command_timeout_is_bounded(tmp_path):
    result = subprocess.run([sys.executable, str(ROOT / "scripts/ci/run.py"), "--name", "timeout", "--timeout", "1", "--",
                             sys.executable, "-c", "import time; time.sleep(10)"],
                            env={**os.environ, "CI_EVIDENCE_DIR": str(tmp_path)}, capture_output=True, text=True, timeout=8)
    assert result.returncode == 124
    assert json.loads((tmp_path / "events.jsonl").read_text())["category"] == "timeout"


def deployment():
    return {"metadata": {"generation": 2}, "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "backend"}},
            "template": {"spec": {"containers": [{"name": "api", "image": IMAGE}]}}},
            "status": {"observedGeneration": 2, "replicas": 1, "updatedReplicas": 1, "readyReplicas": 1, "availableReplicas": 1}}


def test_live_digest_and_http_are_both_required(monkeypatch):
    value = deployment()
    pods = [{"metadata": {}, "status": {"containerStatuses": [{"name": "api", "ready": True, "imageID": IMAGE}]}}]
    def get(*args):
        if args[1] == "deployment":
            return value
        if args[1] == "pods":
            return {"items": pods}
        return {"spec": {"clusterIP": "10.0.0.1", "ports": [{"port": 8000}]}}
    selftest = {"passed": True, "checks": []}

    @contextmanager
    def response(url, *args, **kwargs):
        class Healthy:
            status = 200

            def read(self):
                return json.dumps(selftest).encode()
        yield Healthy()
    monkeypatch.setattr(verify_rollout, "get", get)
    monkeypatch.setattr(verify_rollout.urllib.request, "urlopen", response)
    assert verify_rollout.verify("nexora-backend", IMAGE, "api")["functional_selftest"] == "passed"
    # Healthy, ready and digest-correct - but the business logic fails: the rollout is not verified.
    selftest.update(passed=False, checks=[{"name": "runbook_retrieval", "passed": False}])
    with pytest.raises(ValueError, match="functional self-test failed: \\['runbook_retrieval'\\]"):
        verify_rollout.verify("nexora-backend", IMAGE, "api")
    selftest.update(passed=True, checks=[])
    pods[0]["status"]["containerStatuses"][0]["imageID"] = "example.com/other@sha256:" + "c" * 64
    with pytest.raises(ValueError, match="digest"):
        verify_rollout.verify("nexora-backend", IMAGE, "api")
    pods[0]["status"]["containerStatuses"][0]["imageID"] = IMAGE
    value["status"]["readyReplicas"] = 0
    with pytest.raises(ValueError, match="readiness"):
        verify_rollout.verify("nexora-backend", IMAGE, "api")


def test_cloud_build_and_publish_require_all_security_gates():
    import yaml
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    assert set(ci["jobs"]["publish"]["needs"]) == {"verify", "platform-security", "secrets"}
    cloud = yaml.safe_load((ROOT / "deploy/gcp/cloudbuild.yaml").read_text())
    steps = {s["id"]: s for s in cloud["steps"]}
    assert steps["platform"]["waitFor"] == steps["validation"]["waitFor"] == ["trusted-ci"]
    assert steps["push"]["waitFor"] == ["scan-built-images", "integration-tests"]
    assert steps["still-current"]["waitFor"] == ["push"]
    assert steps["deploy"]["waitFor"] == ["still-current"]
    assert all("@sha256:" in s["name"] for s in steps.values())
    original = copy.deepcopy(cloud)
    assert original["availableSecrets"]["secretManager"][0]["env"] == "NEXORA_GITHUB_CI_TOKEN"


def test_ci_failure_signals_survive_rag_query_budget():
    from backend.services.rag_service import retrieval_query
    for signal in ["CVE-2026-49272 oauthlib 4.0.0 HIGH fixed 4.0.1", "no space left on device", "node: Exec format error"]:
        query = retrieval_query('pip download metadata\n' * 1000 + signal + '\n')
        assert signal in query and len(query) <= 1000


def test_starter_and_standalone_publication_carry_ci_dependencies():
    from backend.services.project_context import starter_files
    from backend.services.github_service import GitHubService
    from backend.core.security import content_hash
    from types import SimpleNamespace
    files = starter_files('fastapi-web')
    assert 'requirements.lock' in files
    assert '--require-hashes -r requirements.lock' in files['Dockerfile']
    project = SimpleNamespace(name='standalone', files=files, approved_hash=content_hash(files))
    body = SimpleNamespace(content_hash=project.approved_hash, branch='review')
    captured = []
    def request(method, path, **kwargs):
        if path == 'git/ref/heads/main':
            return {'object': {'sha': 'base'}}
        if path == 'git/commits/base':
            return {'tree': {'sha': 'tree'}}
        if path == 'git/trees/tree':
            return {'tree': []}
        if path == 'git/trees':
            captured.extend(kwargs['json']['tree'])
        if path == 'pulls':
            return {'html_url': 'https://github.com/owner/repo/pull/1'}
        return {'sha': 'created'}
    gh = object.__new__(GitHubService)
    gh.external_repository = False
    gh.request = request
    gh.publish(project, body)
    paths = {entry['path'] for entry in captured}
    assert {'requirements-ci.lock', 'scripts/container_smoke.py', 'scripts/ci/run.py',
            'scripts/ci/verify_containers.sh', 'scripts/ci/security_control.py', 'scripts/ci/inspect_published_image.py'} <= paths


@pytest.mark.parametrize("compare,current", [
    ({"status": "identical"}, True),
    ({"status": "ahead", "ahead_by": 1, "files": [{"filename": "docs/GUIDE.md"}, {"filename": "README.md"}]}, True),
    ({"status": "ahead", "ahead_by": 1, "files": [{"filename": "README.md"}, {"filename": "backend/main.py"}]}, False),
    ({"status": "ahead", "ahead_by": 300, "files": [{"filename": "docs/x.md"}] * 300}, False),
    ({"status": "ahead", "ahead_by": 1, "files": []}, False),
    ({"status": "diverged"}, False),
    ({"status": "behind"}, False),
])
def test_superseded_commit_never_races_a_newer_deployable_commit(compare, current):
    from scripts.ci.github_gate import currency

    assert currency(compare)["current"] is current


def test_failed_and_evicted_pods_do_not_fail_rollout_verification(monkeypatch):
    value = deployment()
    healthy = {"metadata": {}, "status": {"phase": "Running", "containerStatuses": [{"name": "api", "ready": True, "imageID": IMAGE}]}}
    evicted = {"metadata": {}, "status": {"phase": "Failed", "reason": "Evicted", "containerStatuses": []}}

    def get(*args):
        if args[1] == "deployment":
            return value
        if args[1] == "pods":
            return {"items": [evicted, healthy]}
        return {"spec": {"clusterIP": "10.0.0.1", "ports": [{"port": 8000}]}}

    @contextmanager
    def response(*args, **kwargs):
        class Healthy:
            status = 200

            def read(self):
                return b'{"passed": true, "checks": []}'
        yield Healthy()
    monkeypatch.setattr(verify_rollout, "get", get)
    monkeypatch.setattr(verify_rollout.urllib.request, "urlopen", response)
    assert verify_rollout.verify("nexora-backend", IMAGE, "api")["digest_verified"]


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_timeout_stops_the_whole_command_tree_and_keeps_evidence(tmp_path):
    pidfile = tmp_path / "child.pid"
    command = f"sleep 120 & echo $! > {pidfile}; echo started; wait"
    result = subprocess.run([sys.executable, str(ROOT / "scripts/ci/run.py"), "--name", "tree", "--timeout", "2", "--",
                             "sh", "-c", command],
                            env={**os.environ, "CI_EVIDENCE_DIR": str(tmp_path)}, capture_output=True, text=True, timeout=30)
    assert result.returncode == 124
    assert "started" in result.stdout and "started" in (tmp_path / "tree.log").read_text()
    import time
    deadline = time.monotonic() + 5
    while _alive(int(pidfile.read_text())) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not _alive(int(pidfile.read_text())), "grandchild survived the step timeout"


def test_cancelled_step_records_evidence_and_stops_children(tmp_path):
    import signal
    import time

    pidfile = tmp_path / "child.pid"
    process = subprocess.Popen([sys.executable, str(ROOT / "scripts/ci/run.py"), "--name", "cancel", "--timeout", "60", "--",
                                "sh", "-c", f"sleep 120 & echo $! > {pidfile}; wait"],
                               env={**os.environ, "CI_EVIDENCE_DIR": str(tmp_path)}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    deadline = time.monotonic() + 10
    while not pidfile.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    process.send_signal(signal.SIGTERM)
    assert process.wait(timeout=30) == 130
    record = json.loads((tmp_path / "events.jsonl").read_text())
    assert record["category"] == "cancelled" and (tmp_path / "cancel-diagnosis.json").exists()
    deadline = time.monotonic() + 5
    while _alive(int(pidfile.read_text())) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not _alive(int(pidfile.read_text()))


def test_main_pushes_are_never_cancelled_and_cloud_timeouts_fit_the_lease():
    import yaml

    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    assert workflow["concurrency"]["cancel-in-progress"] == "${{ !(github.event_name == 'push' && github.ref == 'refs/heads/main') }}"
    assert "github.event_name == 'push' && github.ref == 'refs/heads/main' && github.sha" in workflow["concurrency"]["group"]
    # Every commit on every branch is built and tested.
    assert workflow["on"]["push"]["branches"] == ["**"]
    build = yaml.safe_load((ROOT / "deploy/gcp/cloudbuild.yaml").read_text())
    steps = {step["id"]: step for step in build["steps"]}

    def seconds(value):
        return int(value.rstrip("s"))

    # Sequential worst case: gate, slower image build, scan, push, currency, deploy.
    worst = sum(seconds(steps[name]["timeout"]) for name in ["trusted-ci", "platform", "scan-built-images", "push", "still-current", "deploy"])
    assert worst <= seconds(build["timeout"])
    deploy = " ".join(steps["deploy"]["args"])
    from scripts.ci.platform_lease import DURATION
    assert "--kill-after=900 2400" in deploy and DURATION >= 2400 + 900
    assert seconds(steps["deploy"]["timeout"]) > 2400 + 900
    for name in ["platform", "validation", "integration-tests", "scan-built-images", "push", "still-current", "deploy"]:
        assert "/workspace/superseded" in " ".join(steps[name]["args"]), name
    assert steps["still-current"]["secretEnv"] == ["NEXORA_GITHUB_CI_TOKEN"]
    assert steps["deploy"]["waitFor"] == ["still-current"]


@pytest.mark.parametrize("lease,expired", [
    ({"spec": {"renewTime": "2026-01-01T00:00:00.000000Z", "leaseDurationSeconds": 3300}}, True),
    ({"spec": {"renewTime": "2099-01-01T00:00:00.000000Z", "leaseDurationSeconds": 3300}}, False),
    # Leases without a duration use the backend's legacy bound.
    ({"spec": {}, "metadata": {"creationTimestamp": "2026-01-01T00:00:00Z"}}, True),
    ({"spec": {}, "metadata": {}}, False),
])
def test_platform_lease_expiry_matches_backend_semantics(lease, expired):
    from datetime import datetime, timezone
    from scripts.ci.platform_lease import expired as is_expired

    assert is_expired(lease, datetime.now(timezone.utc)) is expired


def test_deploy_refuses_clearly_outside_vm_hours():
    import yaml

    steps = {s["id"]: s for s in yaml.safe_load((ROOT / "deploy/gcp/cloudbuild.yaml").read_text())["steps"]}
    script = steps["deploy"]["args"][-1]
    assert script.index("value(status)") < script.index("gcloud compute scp")
    assert '"$$state" != RUNNING' in script and "Nothing changed" in script


def test_publish_retries_only_the_registry_read_after_write():
    import yaml

    publish = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["publish"]
    script = next(s["run"] for s in publish["steps"] if s.get("name") == "Publish tested main image")
    checkout = publish["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@") and checkout["with"]["persist-credentials"] is False
    assert script.index('imagetools create') < script.index('inspect_published_image.py')
    assert script.count("docker push") == 2 and script.count("imagetools create") == 1


@pytest.mark.parametrize('outputs,expected,sleeps', [
    (['not found', 'ready'], 0, [2]),
    (['not found', 'not found', 'not found'], 1, [2, 4]),
    (['unauthorized'], 1, []),
    (['TLS handshake timeout'], 1, []),
    (['not found\npermission denied'], 1, []),
])
def test_published_manifest_retries_only_verified_visibility_response(outputs, expected, sleeps):
    from scripts.ci.inspect_published_image import inspect
    from types import SimpleNamespace
    image = 'ghcr.io/owner/repo:' + 'a' * 40
    attempts = []
    delays = []
    def run(command, **kwargs):
        output = outputs[len(attempts)]
        attempts.append(command)
        assert command == ['docker', 'buildx', 'imagetools', 'inspect', image]
        return SimpleNamespace(returncode=0 if output == 'ready' else 1,
                               stdout=('ERROR: ' + image + ': ' + output) if output != 'ready' else 'Name: ' + image)
    assert inspect(image, run=run, sleep=delays.append) == expected
    assert delays == sleeps and len(attempts) == len(sleeps) + 1


def test_gate_falls_back_to_build_verification_only_when_github_started_no_job():
    """1 Dec: an exhausted Actions allowance completed every run as 'failure' without starting a job. That is
    'not run', verified by the build itself; a run in which any step executed and failed is still rejected."""
    from scripts.ci.github_gate import never_started

    record = {"id": 11, "head_sha": SHA, "event": "push", "head_branch": "main", "path": ".github/workflows/ci.yml",
              "head_repository": {"full_name": "owner/repo"}, "repository": {"full_name": "owner/repo"},
              "status": "completed", "conclusion": "failure", "run_number": 3}
    blocked = {"jobs": [{"name": "verify", "conclusion": "failure", "steps": []},
                        {"name": "secrets", "conclusion": "failure", "steps": []}]}
    result = wait_for_ci(lambda: {"workflow_runs": [record]}, "owner/repo", SHA, fetch_jobs=lambda run_id: blocked)
    assert result["conclusion"] == "not_run" and result["ci_run_id"] == 11
    real_failure = {"jobs": [{"name": "verify", "conclusion": "failure", "steps": [
        {"name": "Set up job", "conclusion": "success"}, {"name": "Pytest", "conclusion": "failure"}]},
        {"name": "secrets", "conclusion": "failure", "steps": []}]}
    assert not never_started(real_failure)
    with pytest.raises(ValueError, match="rejected"):
        wait_for_ci(lambda: {"workflow_runs": [record]}, "owner/repo", SHA, fetch_jobs=lambda run_id: real_failure)
    assert not never_started({"jobs": []}), "no jobs at all is not evidence that GitHub could not run them"
    for conclusion in ("cancelled", "timed_out", "startup_failure"):
        with pytest.raises(ValueError, match="rejected"):
            wait_for_ci(lambda: {"workflow_runs": [{**record, "conclusion": conclusion}]}, "owner/repo", SHA,
                        fetch_jobs=lambda run_id: blocked)


def test_build_runs_the_ci_checks_itself_when_github_could_not():
    import yaml

    build = yaml.safe_load((ROOT / "deploy/gcp/cloudbuild.yaml").read_text())
    steps = {step["id"]: step for step in build["steps"]}
    gate = steps["trusted-ci"]["args"][-1]
    assert gate.index("github_gate.py admit") < gate.index("cloud-ci-required") < gate.index("scripts/ci/cloud_ci.sh")
    script = (ROOT / "scripts/ci/cloud_ci.sh").read_text()
    for check in ("--require-hashes -r requirements-ci.lock", "exceptions_check.py", "ast_check.py", "ruff check .",
                  "pytest -m 'not integration'", "bandit -q -r backend rag scripts", "security-policy.env"):
        assert check in script, check
    assert script.startswith("#!/usr/bin/env bash") and "set -euo pipefail" in script
    scan = steps["scan-built-images"]["args"][-1]
    assert "cloud-ci-required" in scan and "gitleaks:v8.30.1@sha256:" in scan and " dir /repo " in scan
    # The file scan honours the same reviewed, expiring exceptions as the history scan (build 4f8409d0 failed
    # closed on two of them before the ignore file was passed explicitly).
    assert "--gitleaks-ignore-path /repo/.gitleaksignore" in scan


def test_ci_runs_the_integration_tests_it_can_and_excludes_only_live_ones():
    import yaml

    selection = "integration and not live"
    steps = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["verify"]["steps"]
    names = [step.get("name", "") for step in steps]
    step = next(s for s in steps if s.get("name", "").startswith("Integration tests"))
    assert names.index("Pytest") < steps.index(step) < names.index("Bandit")
    # A missing Docker daemon fails the test instead of skipping it; the step is bounded and leaves JUnit evidence.
    assert step["env"]["NEXORA_DOCKER_TEST"] == "1" and step["timeout-minutes"] == 10
    assert f"-m '{selection}'" in step["run"] and "--timeout 540" in step["run"]
    assert "--junitxml=.ci-evidence/integration-pytest.xml" in step["run"]
    # Cloud Build runs the same selection when it ran CI itself, before anything is pushed.
    cloud = {s["id"]: s for s in yaml.safe_load((ROOT / "deploy/gcp/cloudbuild.yaml").read_text())["steps"]}
    script = cloud["integration-tests"]["args"][-1]
    assert cloud["integration-tests"]["waitFor"] == ["trusted-ci"] and "integration-tests" in cloud["push"]["waitFor"]
    assert "cloud-ci-required" in script and "NEXORA_DOCKER_TEST=1" in script and f'-m "{selection}"' in script
    assert "--require-hashes -r requirements-ci.lock" in script and "python:3.13.18-slim@sha256:" in script
    assert "--junitxml=.ci-evidence/integration-pytest.xml" in script and 'test "$$code" = 0' in script
    # Exactly the Docker test is selected; everything needing a cluster, credentials or a model is marked live.
    collected = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
                                "-m", selection], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert [line for line in collected.stdout.splitlines() if "::" in line] == [
        "tests/test_integration.py::test_container_build_and_health"]
    live = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
                           "-m", "integration and live"], cwd=ROOT, capture_output=True, text=True, timeout=120)
    ids = [line for line in live.stdout.splitlines() if "::" in line]
    assert len(ids) == 11 and all(i.startswith(("tests/test_artifact_runtime.py::", "tests/test_integration.py::test_real_",
                                                "tests/test_rag.py::test_real_retrieval")) for i in ids)


def test_ci_runs_generated_app_tests_in_a_locked_down_container():
    import yaml

    steps = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["verify"]["steps"]
    pytest_step = next(s for s in steps if s.get("name") == "Pytest")["run"]
    assert 'bash scripts/ci/app_tests.sh "$APP_ROOT"' in pytest_step
    assert 'PYTHONPATH="$APP_ROOT"' not in pytest_step and '"$APP_ROOT/tests"' not in pytest_step
    script = (ROOT / "scripts/ci/app_tests.sh").read_text()
    test_run = script[script.index("--network=none"):]
    for flag in ("--network=none", "--read-only", "--cap-drop ALL", "--security-opt no-new-privileges",
                 '--user "$user"', "--pids-limit", "--memory", '"$PWD/$app:/src:ro"', '"$deps:/deps:ro"'):
        assert flag in test_run, flag
    # Dependencies come only from the reviewed, hash-pinned lock, installed before any generated file is mounted.
    install = script[:script.index("--network=none")]
    assert "--require-hashes" in install and "requirements-ci.lock" in install and "$app" not in install.split("docker run", 1)[1]
    assert "python:3.13.18-slim@sha256:" in script
