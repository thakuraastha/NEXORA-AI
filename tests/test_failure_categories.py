"""Failure categories that were generic: database connectivity, readiness / liveness probes and failed CI runs.

Each is diagnosed deterministically from real evidence (application log lines, the kubelet's probe events, the CI
run's failed step and its STB-5 classification artifact), works without Ollama or retrieval, and only leads to an
automatic action when the evidence ties the failure to a release NEXORA can undo."""
from datetime import datetime, timedelta, timezone
import io
import json
from types import SimpleNamespace
import zipfile

import pytest

from tests.test_self_healing import (FakeCluster, OLD_DIGEST, evidence, healing, pod, run_to_validation,  # noqa: F401
                                     template)

PG_REFUSED = ('psycopg2.OperationalError: connection to server at "orders-db" (10.43.0.12), port 5432 failed: '
              "Connection refused")


# --------------------------------------------------------------------------- database connectivity


@pytest.mark.parametrize("line, target, error", [
    (PG_REFUSED, "orders-db:5432", "connection refused"),
    ("dial tcp 10.43.0.12:5432: connect: connection refused", "10.43.0.12:5432", "connection refused"),
    ("Timeout connecting to postgres:5432 after 5000ms", "postgres:5432", "timeout"),
    ("redis.exceptions.ConnectionError: Error 111 connecting to cache:6379. Connection refused.", "cache:6379",
     "connection refused"),
    ("sqlalchemy.exc.OperationalError: (psycopg2.OperationalError) could not connect to server", None, "could not connect"),
])
def test_database_connection_errors_name_the_target_and_the_error(line, target, error):
    from backend.services.rag_service import db_failure, deterministic_diagnosis

    found = db_failure([line])
    assert found["target"] == target and found["error"] == error
    result = deterministic_diagnosis(line)
    assert "db_connectivity" in result["signals"] and result["confidence"] == "confirmed"
    assert "database" in result["summary"] and (target is None or target in result["summary"])


@pytest.mark.parametrize("line", ["upstream connect error: connection refused to payments:8080",
                                  'Readiness probe failed: Get "http://10.0.0.7:8000/health": connect: connection refused',
                                  "GET /quote/2 200"])
def test_other_connection_errors_are_not_called_a_database_failure(line):
    from backend.services.rag_service import db_failure, signals

    assert db_failure([line]) is None and "db_connectivity" not in signals([line])


def db_evidence(verified=None, env_before=None, env_after=None, ready=False):
    before, after = template(image=OLD_DIGEST), template()
    if env_before is not None:
        before["spec"]["containers"][0]["env"] = env_before
    if env_after is not None:
        after["spec"]["containers"][0]["env"] = env_after
    item = evidence([pod(waiting_reason="", restarts=0, ready=ready, last_terminated_reason="")],
                    [{"revision": 4, "template": before}, {"revision": 5, "template": after}], after)
    item["verified_revision"] = verified
    item["alert"] = "NexoraHealingUnavailable"
    item["events"] = [{"type": "Warning", "reason": "Unhealthy", "object": "shop-1",
                       "message": "Readiness probe failed: HTTP probe failed with statuscode: 503"}]
    item["logs"] = [{"pod": "shop-1", "previous": False, "text": "INFO: started\n" + PG_REFUSED + "\nGET /health 503"}]
    return item


def test_database_failure_is_tied_to_readiness_and_outranks_the_probe_symptom():
    from backend.services.healing_service import evidence_log
    from backend.services.incident_service import category
    from backend.services.rag_service import deterministic_diagnosis

    log = evidence_log(db_evidence(verified=5))
    assert ("Database connectivity: orders-db:5432 unreachable (connection refused) in 1 application log line(s); "
            "1 of 1 container(s) not Ready; 1 probe failure event(s)") in log
    result = deterministic_diagnosis(log)
    assert category(result) == "db_connectivity" and result["confidence"] == "confirmed"
    assert "orders-db:5432" in result["summary"]
    assert "probe_failing" in result["signals"], "the probe failure is kept as a symptom, not the headline"
    assert any("no automatic database change" in action for action in result["corrective_actions"])


def test_database_failure_on_a_verified_release_is_handed_to_a_human_never_rolled_back():
    from backend.services import healing_service
    from backend.services.rag_service import deterministic_diagnosis

    item = db_evidence(verified=5)
    result = deterministic_diagnosis(healing_service.evidence_log(item))
    assert healing_service.plan_remediation(item, result) is None
    advice = healing_service.recommendation(item, result)
    assert "orders-db:5432" in advice and "no automatic database change" in advice
    assert "revision 5 was verified healthy" in advice


def test_database_failure_that_began_with_a_new_revision_rolls_back_to_the_verified_one():
    from backend.services import healing_service
    from backend.services.rag_service import deterministic_diagnosis

    item = db_evidence(verified=4)
    plan = healing_service.plan_remediation(item, deterministic_diagnosis(healing_service.evidence_log(item)))
    assert plan["kind"] == "rollback" and plan["verified_target"] is True
    assert plan["template"]["spec"]["containers"][0]["image"] == OLD_DIGEST
    assert "rolled out after the last verified healthy revision 4" in plan["rationale"]


def test_without_a_verified_revision_only_a_changed_database_setting_justifies_a_rollback():
    from backend.services import healing_service
    from backend.services.rag_service import deterministic_diagnosis

    unchanged = db_evidence(verified=None)
    assert healing_service.plan_remediation(unchanged, deterministic_diagnosis(healing_service.evidence_log(unchanged))) is None
    moved = db_evidence(verified=None, env_before=[{"name": "DATABASE_HOST", "value": "db"}],
                        env_after=[{"name": "DATABASE_HOST", "value": "orders-db"}])
    plan = healing_service.plan_remediation(moved, deterministic_diagnosis(healing_service.evidence_log(moved)))
    assert plan["kind"] == "rollback" and "changed the database connection settings" in plan["rationale"]
    assert not healing_service.DB_SETTING.search("container app env UPGRADE_MODE: a -> b")


def test_a_database_outage_run_ends_with_the_specific_recommendation_and_without_model(client, healing, monkeypatch):  # noqa: F811
    """Ollama and retrieval down: the deterministic diagnosis still names the database and plans nothing."""
    from backend.models.tables import Incident
    from backend.services import rag_service

    monkeypatch.setattr(healing, "diagnose", rag_service.diagnose)
    monkeypatch.setattr(rag_service, "model_diagnosis", lambda *a, **k: (_ for _ in ()).throw(ConnectionError("ollama")))
    cluster = FakeCluster(db_evidence(verified=5))
    db, run = run_to_validation(client, healing, cluster)
    assert run.status == "needs_human" and not cluster.clones and not cluster.patches
    assert "orders-db:5432" in run.message and "no automatic database change" in run.message
    assert run.evidence_json["recommendation"] == run.message
    incident = db.get(Incident, run.incident_id)
    assert incident.category == "db_connectivity" and incident.confidence == "confirmed"
    assert incident.validation_status != "passed", "nothing unverified becomes trusted knowledge"


# --------------------------------------------------------------------------- readiness / liveness probes


@pytest.mark.parametrize("message, expected", [
    ("Readiness probe failed: HTTP probe failed with statuscode: 500", "Readiness probe fails with HTTP 500"),
    ('Liveness probe failed: Get "http://10.0.0.7:8000/health": context deadline exceeded (Client.Timeout exceeded '
     'while awaiting headers)', "Liveness probe times out"),
    ('Readiness probe failed: Get "http://10.0.0.7:8000/health": dial tcp 10.0.0.7:8000: connect: connection refused',
     "Readiness probe fails with connection refused"),
    ("Startup probe failed: command \"pg_isready\" exited with 2", "Startup probe command exits with an error"),
])
def test_probe_failures_from_kubelet_events_get_a_specific_diagnosis(message, expected):
    from backend.services.incident_service import category
    from backend.services.rag_service import deterministic_diagnosis

    result = deterministic_diagnosis(f"event Warning Unhealthy shop-1: {message}")
    assert category(result) == "probe_failing" and result["confidence"] == "confirmed"
    assert result["summary"].startswith(expected)


def probe_evidence(verified, ready=False, restarts=0):
    before, after = template(image=OLD_DIGEST), template()
    item = evidence([pod(waiting_reason="", restarts=restarts, ready=ready, last_terminated_reason="")],
                    [{"revision": 2, "template": before}, {"revision": 3, "template": after}], after)
    item["verified_revision"] = verified
    item["events"] = [{"type": "Warning", "reason": "Unhealthy", "object": "shop-1",
                       "message": "Readiness probe failed: HTTP probe failed with statuscode: 500"}]
    item["logs"] = [{"pod": "shop-1", "previous": False, "text": "GET /health 500"}]
    return item


def test_probe_failure_on_a_new_revision_rolls_back_but_on_a_verified_one_goes_to_a_human():
    from backend.services import healing_service
    from backend.services.rag_service import deterministic_diagnosis

    new = probe_evidence(verified=2)
    plan = healing_service.plan_remediation(new, deterministic_diagnosis(healing_service.evidence_log(new)))
    assert plan["kind"] == "rollback" and plan["verified_target"] is True, "readiness alone, yet the release is broken"
    verified = probe_evidence(verified=3, restarts=2)
    result = deterministic_diagnosis(healing_service.evidence_log(verified))
    assert healing_service.plan_remediation(verified, result) is None, "a rollback cannot fix a verified release"
    assert healing_service.recommendation(verified, result).startswith("Readiness probe fails with HTTP 500")


def test_probe_failure_without_a_verified_revision_keeps_the_previous_rules():
    from backend.services import healing_service
    from backend.services.rag_service import deterministic_diagnosis

    unknown = probe_evidence(verified=None)
    assert healing_service.plan_remediation(unknown, deterministic_diagnosis(healing_service.evidence_log(unknown))) is None
    crashing = probe_evidence(verified=None, restarts=3)
    plan = healing_service.plan_remediation(crashing, deterministic_diagnosis(healing_service.evidence_log(crashing)))
    assert plan["kind"] == "rollback" and plan["verified_target"] is False


def test_research_baselines_c_and_d_do_not_see_the_new_probe_signature():
    from backend.services import rag_service

    line = "Readiness probe failed: HTTP probe failed with statuscode: 500"
    excluded = rag_service.baseline_features("D")[1]
    assert "probe_failing" in excluded
    result = rag_service.deterministic_diagnosis(line, exclude=excluded)
    assert "probe_failing" not in result["signals"] and "probe_failed" in result["signals"]


# --------------------------------------------------------------------------- failed CI runs


@pytest.fixture
def ci_cache():
    from backend.services import ci_runs

    ci_runs._failures.clear()
    ci_runs._never_started.clear()
    yield ci_runs
    ci_runs._failures.clear()


@pytest.mark.parametrize("record, expected", [
    ({"step": "pytest", "category": "test_failure", "exit_code": 1}, "quality_gate"),
    ({"step": "trivy-amd64", "category": "security_gate", "exit_code": 1}, "quality_gate"),
    ({"step": "ruff", "category": "command_failure", "exit_code": 1}, "quality_gate"),
    ({"step": "build-amd64", "category": "network", "exit_code": 1}, "infrastructure"),
    ({"step": "pytest", "category": "timeout", "exit_code": 124}, "infrastructure"),
    ({"step": "published-manifest", "category": "authentication", "exit_code": 1}, "infrastructure"),
    ({"step": "ruff", "category": "command_failure", "exit_code": 127}, "infrastructure"),
    ({"step": "build-amd64", "category": "command_failure", "exit_code": 1}, "undetermined"),
])
def test_the_stb5_category_separates_gate_rejections_from_infrastructure(ci_cache, record, expected):
    assert ci_cache.failure_class(record)[0] == expected


def evidence_zip(*records, extra=None):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        bundle.writestr("events.jsonl", "\n".join(json.dumps(r) for r in records) + "\nnot json\n")
        bundle.writestr("pytest.log", "FAILED tests/test_x.py::test_y")
        for name, text in (extra or {}).items():
            bundle.writestr(name, text)
    return buffer.getvalue()


PASSED = {"schema_version": 1, "step": "ruff", "exit_code": 0, "category": "passed", "job": "verify"}
PYTEST_FAILED = {"schema_version": 1, "step": "pytest", "exit_code": 1, "category": "test_failure", "job": "verify"}
NETWORK = {"schema_version": 1, "step": "build-amd64", "exit_code": 1, "category": "network", "job": "verify"}
JOBS = {"jobs": [{"name": "verify", "conclusion": "failure",
                  "steps": [{"name": "Ruff linting", "number": 5, "conclusion": "success"},
                            {"name": "Pytest", "number": 6, "conclusion": "failure"}]},
                 {"name": "secrets", "conclusion": "success", "steps": []}]}
ARTIFACT_URL = "https://api.github.com/repos/o/r/actions/artifacts/{}/zip"


class FakeGitHub:
    def __init__(self, runs, archives, jobs=JOBS):
        self.runs, self.archives, self.jobs, self.downloads = runs, archives, jobs, []

    def request(self, method, path, params=None):
        if path.endswith("/jobs"):
            return self.jobs
        if path.endswith("/artifacts"):
            return {"artifacts": [{"name": name, "archive_download_url": ARTIFACT_URL.format(i), "expired": False,
                                   "size_in_bytes": len(data)} for i, (name, data) in enumerate(self.archives.items())]}
        return {"workflow_runs": self.runs}

    def download(self, url):
        self.downloads.append(url)
        return list(self.archives.values())[int(url.split("/")[-2])]


def failed_run(run_id=31, branch="feature/z"):
    now = datetime.now(timezone.utc)
    return {"id": run_id, "name": "NEXORA CI", "status": "completed", "conclusion": "failure", "head_branch": branch,
            "display_title": "Fix OOMKilled handling", "created_at": (now - timedelta(minutes=9)).isoformat(),
            "updated_at": (now - timedelta(minutes=2)).isoformat(), "html_url": "u31", "head_sha": "e" * 40,
            "run_attempt": 1}


def test_failed_step_and_classification_are_read_from_the_run(ci_cache):
    github = FakeGitHub([failed_run()], {"sbom-verify-0-31-1": b"not a zip",
                                         "ci-evidence-verify-0-31-1": evidence_zip(PASSED, PYTEST_FAILED, NETWORK)})
    fetch = (lambda i: github.request("GET", f"actions/runs/{i}/jobs"),
             lambda i: github.request("GET", f"actions/runs/{i}/artifacts"), github.download)
    run = failed_run()
    detail = ci_cache.failure_detail(run, *fetch)
    assert detail["failed_steps"] == [{"job": "verify", "step": "Pytest", "number": 6}]
    assert detail["classification"]["step"] == "pytest", "the first failed command failed the job"
    assert detail["failure_class"] == "quality_gate" and detail["artifact"] == "ci-evidence-verify-0-31-1"
    assert github.downloads == [ARTIFACT_URL.format(1)], "only evidence artifacts, never the SBOM"
    ci_cache.failure_detail(dict(run), *fetch)
    assert len(github.downloads) == 1, "a completed run attempt is read once"
    ci_cache.failure_detail({**run, "run_attempt": 2}, *fetch)
    assert len(github.downloads) == 2, "a re-run is a new attempt with its own jobs and evidence"
    log = ci_cache.failure_log(run, detail)
    assert "failed at job verify, step 'Pytest'" in log and "-> quality gate rejection" in log
    assert "OOMKilled" not in log, "free-text commit titles never reach the signature matching"


def run_watchdog(github, escalate=None):
    from backend.core.database import get_db
    from backend.main import app
    from backend.services import watchdog

    db = next(app.dependency_overrides[get_db]())
    watchdog.cycle(db, {"ci"}, github=github, **({"escalate": escalate} if escalate else {}))
    return db


def test_a_ci_quality_gate_rejection_opens_an_incident_with_a_confirmed_specific_diagnosis(client, ci_cache):
    from backend.models.tables import Incident, OperationalEvent

    github = FakeGitHub([failed_run()], {"ci-evidence-verify-0-31-1": evidence_zip(PASSED, PYTEST_FAILED)})
    db = run_watchdog(github)
    event = db.query(OperationalEvent).filter_by(kind="ci_failed").one()
    assert "at verify / Pytest (quality gate rejection)" in event.summary
    assert event.evidence_json["failure_class"] == "quality_gate"
    assert event.evidence_json["classification"]["category"] == "test_failure"
    incident = db.get(Incident, event.incident_id)
    assert incident.category == "ci_quality_gate" and incident.confidence == "confirmed"
    assert incident.summary == "A CI quality gate rejected the change: step 'pytest' (test_failure)"
    assert incident.commit_sha == "e" * 40
    assert incident.validation_status != "passed" and incident.deployment_status != "deployed"


def test_a_ci_infrastructure_failure_is_not_reported_as_a_rejected_change(client, ci_cache):
    from backend.models.tables import Incident, OperationalEvent

    github = FakeGitHub([failed_run(32)], {"ci-evidence-verify-0-32-1": evidence_zip(PASSED, NETWORK)},
                        jobs={"jobs": [{"name": "verify", "conclusion": "failure",
                                        "steps": [{"name": "Build candidate image", "number": 9, "conclusion": "failure"}]}]})
    db = run_watchdog(github)
    event = db.query(OperationalEvent).filter_by(kind="ci_failed").one()
    incident = db.get(Incident, event.incident_id)
    assert incident.category == "ci_infrastructure" and incident.confidence == "confirmed"
    assert "infrastructure" in incident.summary and "build-amd64" in incident.summary
    assert "(infrastructure failure)" in event.summary


def test_without_the_artifact_the_ci_incident_names_the_failed_step_but_stays_probable(client, ci_cache):
    from backend.models.tables import Incident, OperationalEvent

    github = SimpleNamespace(request=FakeGitHub([failed_run(33)], {}).request)  # no download support at all
    db = run_watchdog(github)
    event = db.query(OperationalEvent).filter_by(kind="ci_failed").one()
    assert event.evidence_json["failure_class"] == "undetermined"
    assert event.evidence_json["failed_step"] == {"job": "verify", "step": "Pytest", "number": 6}
    incident = db.get(Incident, event.incident_id)
    assert incident.category == "ci_step_failed" and incident.confidence == "probable"
    assert "step 'Pytest'" in incident.summary and "does not show" in incident.summary


def test_an_unreadable_artifact_is_named_and_retried_not_cached(ci_cache):
    calls = []

    def broken(url):
        calls.append(url)
        raise ConnectionError("storage")

    github = FakeGitHub([failed_run(34)], {"ci-evidence-verify-0-34-1": b"x"})
    fetch = (lambda i: github.request("GET", f"actions/runs/{i}/jobs"),
             lambda i: github.request("GET", f"actions/runs/{i}/artifacts"), broken)
    run = failed_run(34)
    detail = ci_cache.failure_detail(run, *fetch)
    assert detail["sources"]["artifact"] == "unavailable (ConnectionError)" and detail["classification"] is None
    ci_cache.failure_detail(run, *fetch)
    assert len(calls) == 2


def test_artifact_download_is_limited_to_the_repositorys_own_archives():
    from backend.services import watchdog

    with pytest.raises(ValueError, match="this repository"):
        watchdog.ActionsReader("o/r", "t").download("https://example.com/repos/o/r/actions/artifacts/1/zip")
    with pytest.raises(ValueError, match="this repository"):
        watchdog.ActionsReader("o/r", "t").download("https://api.github.com/repos/other/r/actions/artifacts/1/zip")


def test_delivery_failure_evidence_is_read_too(ci_cache):
    archive = evidence_zip(extra={"delivery-failure.json": json.dumps({"schema_version": 1,
                                                                        "category": "delivery_preparation_failed"})})
    (record,) = ci_cache.evidence_records(archive)
    assert record["category"] == "delivery_preparation_failed"
    assert ci_cache.failure_class(record)[0] == "undetermined", "not claimed as a gate or an infrastructure failure"
