"""Feature 8: watchdog, circuit breakers, deterministic diagnosis, alert correlation, MTTD/MTTR, self-test."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

AUTH = {"Authorization": "Bearer test-secret"}


def db_session():
    from backend.core.database import get_db
    from backend.main import app

    return next(app.dependency_overrides[get_db]())


# ----------------------------------------------------------------------------- resilience


def test_circuit_breaker_opens_fails_fast_and_recovers():
    from backend.core.resilience import CircuitBreaker, CircuitOpen

    clock = [0.0]
    breaker = CircuitBreaker("test", threshold=3, cooldown=60, clock=lambda: clock[0])

    def boom():
        raise TimeoutError("timed out")

    for _ in range(3):
        with pytest.raises(TimeoutError):
            breaker.call(boom)
    assert breaker.state() == "open"
    with pytest.raises(CircuitOpen):
        breaker.call(lambda: "never called")
    clock[0] = 61
    assert breaker.state() == "half_open" and breaker.call(lambda: "ok") == "ok" and breaker.state() == "closed"
    # Errors that do not indicate unavailability never trip it.
    for _ in range(5):
        with pytest.raises(ValueError):
            breaker.call(lambda: (_ for _ in ()).throw(ValueError("bad output")), counts=lambda exc: False)
    assert breaker.state() == "closed"


def test_retry_is_bounded_backs_off_and_never_retries_real_failures():
    from backend.core.resilience import retry

    sleeps, calls = [], []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError("reset")
        return "done"

    assert retry(flaky, operation="t", transient=lambda e: isinstance(e, ConnectionError), attempts=3, base=1,
                 sleep=sleeps.append) == "done"
    assert len(calls) == 3 and len(sleeps) == 2 and sleeps[1] <= 2
    calls.clear()
    with pytest.raises(AssertionError):
        retry(lambda: calls.append(1) or (_ for _ in ()).throw(AssertionError("wrong answer")), operation="t",
              transient=lambda e: isinstance(e, ConnectionError), attempts=5, sleep=sleeps.append)
    assert len(calls) == 1


# ----------------------------------------------------------------------------- deterministic diagnosis


@pytest.mark.parametrize("log,summary,confidence", [
    ("Reason: OOMKilled\nExit Code: 137", "memory", "confirmed"),
    ("Back-off pulling image: ImagePullBackOff", "image", "confirmed"),
    ("Traceback\nModuleNotFoundError: No module named 'requests'", "module", "confirmed"),
    ("pod/app Back-off restarting failed container", "exiting", "probable"),
    ("everything looks fine here", "no known failure", "insufficient_evidence"),
])
def test_deterministic_diagnosis_grades_its_evidence(log, summary, confidence):
    from backend.services.rag_service import deterministic_diagnosis

    result = deterministic_diagnosis(log)
    assert summary in result["summary"].lower() and result["confidence"] == confidence
    assert result["engine"] == "deterministic" and all(line in log for line in result["evidence"])


def test_diagnosis_keeps_working_when_ollama_is_down(monkeypatch):
    from backend.core.resilience import CircuitOpen
    from backend.services import rag_service

    def down(*args, **kwargs):
        raise CircuitOpen("ollama circuit open")

    monkeypatch.setattr(rag_service, "complete_json", down)
    monkeypatch.setattr(rag_service, "retrieve", lambda q: [])
    result = rag_service.diagnose("Reason: OOMKilled\nExit Code: 137")
    assert result["engine"] == "deterministic" and result["confidence"] == "confirmed"
    assert "CircuitOpen" in result["uncertainty"]


def test_ollama_timeouts_open_the_circuit(monkeypatch):
    from backend.services import llm_service

    assert llm_service.unavailable(TimeoutError("timed out")) and not llm_service.unavailable(ValueError("bad json"))


# ----------------------------------------------------------------------------- watchdog


def stalled_job(db, minutes=10):
    from backend.models.tables import GenerationJob

    old = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    job = GenerationJob(id="j" * 32, status="running", message="Generating", request_json={}, created_at=old, updated_at=old)
    db.add(job)
    db.commit()
    return job


def test_stalled_generation_is_cancelled_with_backoff_then_resolves(client):
    from backend.models.tables import GenerationJob, OperationalEvent
    from backend.services import watchdog

    db = db_session()
    stalled_job(db)
    escalations = []
    watchdog.cycle(db, {"generation_jobs"}, escalate=lambda *a: escalations.append(a))
    job = db.get(GenerationJob, "j" * 32)
    (event,) = db.query(OperationalEvent).all()
    assert job.status == "cancelled" and event.attempts == 1 and event.recovery_log[0]["outcome"] == "applied"
    # The job is no longer running: the next cycle resolves the event (failure cleared), no escalation.
    watchdog.cycle(db, {"generation_jobs"}, escalate=lambda *a: escalations.append(a))
    db.refresh(event)
    assert event.status == "resolved" and event.resolved_at and escalations == []


def test_failed_recovery_backs_off_then_escalates_exactly_once(client):
    from backend.models.tables import OperationalEvent
    from backend.services import watchdog

    db = db_session()
    attempts, escalations = [], []

    def broken():
        attempts.append(1)
        raise RuntimeError("cannot recover")

    finding = watchdog.Finding("test_check", "k", "always failing", "critical", "nexora/test", {}, broken)
    for _ in range(6):
        event = watchdog.record(db, finding)
        event.next_attempt_at = None  # skip the wait: the backoff schedule itself is asserted below
        watchdog.act(db, event, finding, lambda db, e, f: escalations.append(e.id))
    assert len(attempts) == watchdog.MAX_ATTEMPTS == 3
    assert len(escalations) == 1 and event.status == "escalated"
    waits = [entry["attempt"] for entry in event.recovery_log]
    assert waits == [1, 2, 3] and db.query(OperationalEvent).count() == 1, "repeats deduplicate into one event"


def test_backoff_schedule_doubles(client):
    from backend.services import watchdog

    db = db_session()
    finding = watchdog.Finding("test_check", "b", "flaky", recover=lambda: "tried")
    event = watchdog.record(db, finding)
    gaps = []
    for _ in range(3):
        before = datetime.now(timezone.utc)
        event.next_attempt_at = None
        watchdog.act(db, event, finding, lambda *a: None)
        gaps.append(round((event.next_attempt_at.replace(tzinfo=timezone.utc) - before).total_seconds()))
    assert gaps == [30, 60, 120]


def test_missed_backup_heartbeat_escalates_to_an_incident(client):
    from backend.models.tables import Incident, OperationalEvent
    from backend.services import watchdog

    db = db_session()
    watchdog.heartbeat(db, "backup", detail={"bytes": 1}, deadline_seconds=60)
    beat = db.get(watchdog.Heartbeat, "backup")
    beat.last_seen = datetime.now(timezone.utc) - timedelta(hours=2)
    db.commit()
    watchdog.cycle(db, {"heartbeats"})
    event = db.query(OperationalEvent).filter_by(kind="heartbeat_missed").one()
    assert event.status == "escalated" and event.severity == "critical"
    assert db.get(Incident, event.incident_id).source == "watchdog"
    watchdog.heartbeat(db, "backup")
    watchdog.cycle(db, {"heartbeats"})
    db.refresh(event)
    assert event.status == "resolved"


class FakeCluster:
    def __init__(self):
        self.deleted, self.leases_removed = [], []
        self.jobs = [{"metadata": {"name": "nexora-validate-dead"}, "status": {"failed": 2, "startTime": "2026-01-01T00:00:00Z"}},
                     {"metadata": {"name": "nexora-validate-live"}, "status": {"active": 1,
                      "startTime": datetime.now(timezone.utc).isoformat()}}]
        self.lease = {"metadata": {"uid": "u", "resourceVersion": "1"}, "spec": {"holderIdentity": "killed-run"}}

    def validation_jobs(self):
        return [j for j in self.jobs if j["metadata"]["name"] not in self.deleted]

    def delete_validation_job(self, name):
        self.deleted.append(name)

    def operation_lease(self):
        return None if self.leases_removed else self.lease

    def lease_is_expired(self, lease):
        return True

    def delete_expired_lease(self, lease):
        self.leases_removed.append(lease["metadata"]["uid"])

    def record_verified_revisions(self, namespace):
        return {}

    def stuck_deployments(self, namespace):
        return [{"name": "chaos-shop", "message": "ReplicaSet has timed out progressing"}] if namespace == "nexora-chaos" else []


def test_kubernetes_cleanups_are_bounded_and_stuck_deployments_go_to_self_healing(client, monkeypatch):
    from backend.models.tables import HealingRun
    from backend.services import healing_service, watchdog

    monkeypatch.setattr(healing_service, "schedule", lambda run_id: None)
    db, cluster = db_session(), FakeCluster()
    watchdog.cycle(db, {"kubernetes"}, cluster=cluster)
    assert cluster.deleted == ["nexora-validate-dead"], "only the failed job is cleaned up, never the live one"
    assert cluster.leases_removed == ["u"]
    run = db.query(HealingRun).one()
    assert (run.namespace, run.deployment, run.trigger) == ("nexora-chaos", "chaos-shop", "watchdog")
    from backend.models.tables import Incident, OperationalEvent

    stuck = db.query(OperationalEvent).filter_by(healing_run_id=run.id).one()
    assert stuck.incident_id is None and db.query(Incident).count() == 0, "the run records the one incident"


def test_unreachable_ollama_is_reported_and_clears(client):
    from backend.models.tables import OperationalEvent
    from backend.services import watchdog

    db = db_session()

    def refused(url, timeout):
        raise ConnectionError("connection refused")

    watchdog.cycle(db, {"ollama"}, http=refused, escalate=lambda *a: None)
    event = db.query(OperationalEvent).filter_by(kind="ollama_unavailable").one()
    assert event.severity == "critical" and event.evidence_json["error"] == "ConnectionError"
    watchdog.cycle(db, {"ollama"}, http=lambda url, timeout: SimpleNamespace(status_code=200))
    db.refresh(event)
    assert event.status == "resolved"


# ----------------------------------------------------------------------------- alert correlation


def alert(name, status="firing", fingerprint="f1", starts="2026-12-01T00:00:00Z", ends="0001-01-01T00:00:00Z", **labels):
    return {"status": status, "fingerprint": fingerprint, "startsAt": starts, "endsAt": ends,
            "labels": {"alertname": name, "severity": "critical", **labels}, "annotations": {"summary": name + " fired"}}


def test_alerts_are_deduplicated_correlated_and_resolved_with_measured_times(client, monkeypatch):
    from backend.core.config import settings
    from backend.models.tables import Incident, OperationalEvent
    from backend.services import healing_service

    monkeypatch.setattr(settings(), "healing_webhook_token", "hook")
    monkeypatch.setattr(healing_service, "schedule", lambda run_id: None)
    hook = {"Authorization": "Bearer hook"}
    first = [alert("KubePodCrashLooping", fingerprint="a", namespace="shop", pod="cart-7d9f4c6b8d-x2k9p"),
             alert("KubeDeploymentReplicasMismatch", fingerprint="b", namespace="shop", deployment="cart"),
             alert("Watchdog", fingerprint="w")]
    assert client.post("/api/alerts", json={"alerts": first}).status_code == 401
    report = client.post("/api/alerts", json={"alerts": first}, headers=hook).json()
    assert len(report["created"]) == 2, "the Watchdog dead-man's switch is not an incident"
    again = client.post("/api/alerts", json={"alerts": first[:1]}, headers=hook).json()
    assert again["refreshed"] and not again["created"], "a repeated alert is deduplicated"
    db = db_session()
    events = db.query(OperationalEvent).all()
    assert {e.correlation_key for e in events} == {"shop/cart"}
    assert len({e.incident_id for e in events}) == 1 and db.query(Incident).count() == 1, "one incident, one diagnosis"
    resolved = [alert("KubePodCrashLooping", status="resolved", fingerprint="a", namespace="shop", pod="cart-7d9f4c6b8d-x2k9p",
                      ends="2026-12-01T00:05:00Z")]
    client.post("/api/alerts", json={"alerts": resolved}, headers=hook)
    db.expire_all()
    closed = db.query(OperationalEvent).filter_by(kind="KubePodCrashLooping").one()
    assert closed.status == "resolved" and closed.resolved_at.replace(tzinfo=timezone.utc) == datetime(2026, 12, 1, 0, 5, tzinfo=timezone.utc)
    overview = client.get("/api/operations/overview", headers=AUTH).json()
    assert overview["reliability"]["mttr_seconds"] == 300
    assert overview["incidents"][0]["correlation_key"] == "shop/cart" and len(overview["incidents"]) == 1


# ----------------------------------------------------------------------------- functional self-test


def test_selftest_fails_when_business_logic_is_wrong_even_though_http_works(client, monkeypatch):
    from langchain_core.documents import Document

    from backend.services import selftest

    monkeypatch.setattr("rag.retriever.retrieve", lambda q: [Document(page_content="x", metadata={"source": "python_errors.md#x"})])
    monkeypatch.setattr(selftest, "CASES", [selftest.static_analysis, selftest.runbook_retrieval, selftest.deterministic_diagnosis])
    healthy = client.get("/api/selftest")
    assert healthy.status_code == 200 and healthy.json()["passed"] and "detail" not in healthy.json()["checks"][0]
    # Retrieval still answers - but with the wrong runbook. That is a failure, not a 200.
    monkeypatch.setattr("rag.retriever.retrieve", lambda q: [Document(page_content="x", metadata={"source": "deployment_runbooks.md#x"})])
    broken = client.get("/api/selftest")
    assert broken.status_code == 503 and not broken.json()["passed"]
    assert [c["name"] for c in broken.json()["checks"] if not c["passed"]] == ["runbook_retrieval"]


def test_selftest_database_case_checks_the_migrated_schema(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend.core.migrations import upgrade
    from backend.services import selftest

    engine = create_engine("sqlite:///" + str(tmp_path / "n.db"))
    upgrade(engine)
    monkeypatch.setattr("backend.core.database.SessionLocal", sessionmaker(engine))
    passed, detail = selftest.database()
    from backend.core.migrations import HEAD

    assert passed and detail["schema"] == HEAD
    engine.dispose()


def test_exporter_labels_do_not_hijack_correlation():
    """Live finding: kube-state-metrics alerts carry service=<the exporter>; the pod must win."""
    from backend.services.alert_service import correlation_key

    live = {"alertname": "KubePodCrashLooping", "container": "app", "endpoint": "http", "instance": "10.42.0.50:8080",
            "job": "kube-state-metrics", "namespace": "nexora-chaos", "pod": "chaos-shop-64f884d4fc-shpzb",
            "reason": "CrashLoopBackOff", "service": "nexora-monitoring-kube-state-metrics", "severity": "warning"}
    assert correlation_key(live) == "nexora-chaos/chaos-shop"
    assert correlation_key({"namespace": "nexora", "service": "nexora-backend"}) == "nexora/nexora-backend"


def test_ci_monitoring_uses_a_read_only_client_and_reports_failed_branches(client, monkeypatch):
    from backend.models.tables import OperationalEvent
    from backend.services import watchdog

    with pytest.raises(ValueError, match="read-only"):
        watchdog.ActionsReader("o/r", "t").request("POST", "actions/runs/1/rerun")
    now = datetime.now(timezone.utc)
    runs = {"workflow_runs": [
        {"id": 3, "status": "completed", "conclusion": "failure", "head_branch": "ci-control/x", "display_title": "broken",
         "created_at": (now - timedelta(minutes=9)).isoformat(), "updated_at": (now - timedelta(minutes=2)).isoformat(),
         "html_url": "u3", "head_sha": "c" * 40},
        {"id": 2, "status": "completed", "conclusion": "success", "head_branch": "main", "display_title": "ok",
         "created_at": (now - timedelta(minutes=20)).isoformat(), "updated_at": (now - timedelta(minutes=14)).isoformat(),
         "html_url": "u2", "head_sha": "b" * 40}]}
    github = SimpleNamespace(request=lambda method, path, params=None: runs)
    db = db_session()
    watchdog.cycle(db, {"ci"}, github=github, escalate=lambda *a: None)
    event = db.query(OperationalEvent).filter_by(kind="ci_failed").one()
    assert event.correlation_key == "ci/ci-control/x" and event.evidence_json["run_id"] == 3
    assert watchdog.CI_RATIO._value.get() == 0.5
    runs["workflow_runs"].insert(0, {**runs["workflow_runs"][0], "id": 4, "conclusion": "success",
                                     "updated_at": now.isoformat()})
    watchdog.cycle(db, {"ci"}, github=github)
    db.refresh(event)
    assert event.status == "resolved", "a later green run on the branch clears the failure"


def test_an_alert_handed_to_self_healing_shares_the_runs_incident_instead_of_a_second_one(client, monkeypatch):
    """Live 1 Dec: every chaos failure produced two incidents; the alert one had category and severity 'unknown'."""
    from backend.core.config import settings
    from backend.models.tables import HealingRun, Incident, OperationalEvent
    from backend.services import healing_service, incident_service

    monkeypatch.setattr(settings(), "healing_webhook_token", "hook")
    monkeypatch.setattr(healing_service, "schedule", lambda run_id: None)
    monkeypatch.setattr(healing_service, "exists", lambda cluster, namespace, deployment: True)
    hook = {"Authorization": "Bearer hook"}
    oom = alert("NexoraHealingOOMKilled", fingerprint="o", namespace="nexora-chaos", deployment="chaos-shop")
    report = client.post("/api/alerts", json={"alerts": [oom]}, headers=hook).json()
    assert len(report["healing_runs"]) == 1
    db = db_session()
    assert db.query(Incident).count() == 0, "the run records the incident once it has evidence"
    # A second alert for the same workload joins the open run, still without an incident of its own.
    crash = alert("NexoraHealingCrashLoop", fingerprint="c", namespace="nexora-chaos", pod="chaos-shop-7d9f4c6b8d-x2k9p")
    client.post("/api/alerts", json={"alerts": [crash]}, headers=hook)
    db.expire_all()
    run = db.query(HealingRun).one()
    events = db.query(OperationalEvent).all()
    assert len(events) == 2 and {e.healing_run_id for e in events} == {run.id} and db.query(Incident).count() == 0
    # The run's diagnosis records the incident; both alerts now point at it.
    incident = incident_service.record(db, signal="OOMKilled", diagnosis={"summary": "oom"}, source="self-healing")
    healing_service.link_events(db, run, incident)
    db.expire_all()
    assert {e.incident_id for e in db.query(OperationalEvent).all()} == {incident.id}


def test_an_alert_without_self_healing_gets_a_complete_record(client, monkeypatch):
    from backend.core.config import settings
    from backend.models.tables import Incident

    monkeypatch.setattr(settings(), "healing_webhook_token", "hook")
    hook = {"Authorization": "Bearer hook"}
    down = alert("NexoraEndpointDown", fingerprint="d", namespace="nexora", deployment="nexora-frontend")
    client.post("/api/alerts", json={"alerts": [down]}, headers=hook)
    row = db_session().query(Incident).one()
    assert (row.source, row.severity, row.application) == ("alertmanager", "critical", "nexora/nexora-frontend")
    assert row.category == "alert:NexoraEndpointDown", "no log signature: the alert name is the category"


def test_a_retired_heartbeat_stops_being_supervised_and_its_events_resolve(client):
    from datetime import datetime, timedelta, timezone

    from backend.models.tables import Heartbeat, OperationalEvent
    from backend.services import watchdog

    auth = {"Authorization": "Bearer test-secret"}
    assert client.post("/api/operations/heartbeats/failure-matrix", json={"status": "ok", "deadline_seconds": 60},
                       headers=auth).status_code == 200
    db = db_session()
    beat = db.query(Heartbeat).filter_by(name="failure-matrix").one()
    beat.last_seen = datetime.now(timezone.utc) - timedelta(hours=2)
    db.commit()
    watchdog.cycle(db, {"heartbeats"}, escalate=lambda *a: None)
    assert db.query(OperationalEvent).filter(OperationalEvent.kind == "heartbeat_missed",
                                             OperationalEvent.status != "resolved").count() == 1
    assert watchdog.HEARTBEAT_LATE.labels("failure-matrix")._value.get() == 1

    assert client.delete("/api/operations/heartbeats/failure-matrix").status_code == 401
    assert client.delete("/api/operations/heartbeats/failure-matrix", headers=auth).json() == {"name": "failure-matrix",
                                                                                              "retired": True}
    db.expire_all()
    assert db.query(Heartbeat).filter_by(name="failure-matrix").count() == 0
    assert db.query(OperationalEvent).filter(OperationalEvent.kind == "heartbeat_missed",
                                             OperationalEvent.status != "resolved").count() == 0
    assert ("failure-matrix",) not in watchdog.HEARTBEAT_LATE._metrics, "the overdue gauge no longer fires the alert"
    assert watchdog.cycle(db, {"heartbeats"})["heartbeats"] == 0
    assert client.delete("/api/operations/heartbeats/failure-matrix", headers=auth).status_code == 404
