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
    @contextmanager
    def response(*args, **kwargs):
        class Healthy:
            status = 200
        yield Healthy()
    monkeypatch.setattr(verify_rollout, "get", get)
    monkeypatch.setattr(verify_rollout.urllib.request, "urlopen", response)
    assert verify_rollout.verify("nexora-backend", IMAGE, "api")["digest_verified"]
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
    assert steps["push"]["waitFor"] == ["scan-built-images"]
    assert steps["deploy"]["waitFor"] == ["push"]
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
            'scripts/ci/verify_containers.sh', 'scripts/ci/security_control.py'} <= paths
