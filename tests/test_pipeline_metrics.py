"""Generation queue depth and runtime validation metrics, their alerts and their dashboard panels."""
from pathlib import Path

import pytest
from prometheus_client import REGISTRY
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
import yaml

from backend.core import telemetry
from backend.core.database import Base
from backend.models.tables import GenerationJob
from backend.services.job_service import QUEUE_LIMIT, queue_depth

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def sessions():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    yield sessionmaker(engine, expire_on_commit=False)
    engine.dispose()


def add_jobs(sessions, statuses, workspace_id=1):
    import uuid

    with sessions() as db:
        for status in statuses:
            db.add(GenerationJob(id=uuid.uuid4().hex, status=status, request_json={}, workspace_id=workspace_id))
        db.commit()


def samples(collector):
    return {sample.labels["status"]: sample.value for family in collector.collect() for sample in family.samples}


def test_queue_depth_counts_queued_and_in_flight_jobs_of_every_workspace(sessions):
    from backend.core.tenancy import scope

    add_jobs(sessions, ["queued", "queued", "running", "completed", "failed", "cancelled", "saving"])
    add_jobs(sessions, ["queued"], workspace_id=2)
    collector = telemetry.GenerationQueueCollector(sessions)
    assert samples(collector) == {"queued": 3, "running": 1, "validating": 0, "saving": 1}
    # The one worker serves all workspaces: a request-scoped session still sees the global queue.
    token = scope.set(1)
    try:
        with sessions() as db:
            assert queue_depth(db) == {"queued": 3, "running": 1, "validating": 0, "saving": 1}
    finally:
        scope.reset(token)


def test_queue_depth_reports_zero_when_idle_and_nothing_when_the_database_is_unreadable(sessions):
    assert samples(telemetry.GenerationQueueCollector(sessions)) == {"queued": 0, "running": 0, "validating": 0, "saving": 0}

    def broken():
        raise RuntimeError("database unavailable")

    # No sample rather than a misleading zero.
    assert list(telemetry.GenerationQueueCollector(broken).collect()) == []


def test_queue_depth_is_exposed_on_metrics(client, sessions, monkeypatch):
    assert telemetry._queue_collector is not None, "instrument(app) registers the collector"
    monkeypatch.setattr(telemetry._queue_collector, "sessions", sessions)
    add_jobs(sessions, ["queued", "running", "running"])
    body = client.get("/metrics").text
    assert 'nexora_generation_queue_depth{status="queued"} 1.0' in body
    assert 'nexora_generation_queue_depth{status="running"} 2.0' in body


@pytest.mark.parametrize("result,labels", [
    ({"status": "unavailable", "executor": "kubernetes", "detail": "no digest"}, ("unavailable", "config")),
    ({"status": "unavailable", "job_name": "validate-x", "detail": "Two validation Jobs are already active"},
     ("unavailable", "submit")),
    ({"status": "failed", "job_name": "validate-x", "job_uid": "u", "detail": "deadline exceeded"}, ("failed", "run")),
    ({"status": "unavailable", "job_name": "validate-x", "job_uid": "u", "detail": "ApiException"},
     ("unavailable", "run")),
    ({"status": "failed", "job_name": "validate-x", "job_uid": "u", "pods": []}, ("failed", "tests")),
    ({"status": "passed", "job_name": "validate-x", "job_uid": "u", "pods": [{}]}, ("passed", "tests")),
    ({"status": "surprise", "job_name": "validate-x", "job_uid": "u", "pods": []}, ("other", "tests")),
])
def test_runtime_validation_results_are_counted_with_bounded_labels(result, labels):
    def value():
        return REGISTRY.get_sample_value("nexora_runtime_validation_total",
                                         {"result": labels[0], "stage": labels[1]}) or 0

    before = value()
    telemetry.record_runtime_validation(result)
    assert value() == before + 1


def test_runtime_validation_stages_match_the_evidence_validate_runtime_records():
    """The stage is read from evidence keys; if artifact_validation renames them, this fails rather than
    every result silently landing in one stage."""
    source = (ROOT / "backend/services/artifact_validation.py").read_text()
    for key in ('"job_name"', 'evidence["job_uid"]', '"pods": statuses'):
        assert key in source, key
    # The durable validation worker records each finished run's result before storing it.
    worker = (ROOT / "backend/services/validation_runs.py").read_text()
    call = worker.index("result = (validate or _validate_runtime())(files)")
    assert worker.index("record_runtime_validation(result)", call) < worker.index("finish(factory, identifier, result)", call)


def rules():
    document = yaml.safe_load((ROOT / "kubernetes/monitoring/operations-alerts.yaml").read_text())
    return {rule["alert"]: rule for group in document["spec"]["groups"] for rule in group["rules"]}


def test_queue_saturation_and_validation_failure_bursts_alert():
    alerts = rules()
    queue = alerts["NexoraGenerationQueueSaturated"]
    # The replicas each report the global queue: aggregate with max, and alert at the admission limit.
    assert queue["expr"] == f"max(sum without (status) (nexora_generation_queue_depth)) >= {QUEUE_LIMIT}"
    assert queue["for"] == "10m" and queue["labels"]["severity"] == "warning"
    burst = alerts["NexoraRuntimeValidationFailures"]
    assert 'nexora_runtime_validation_total{result=~"failed|unavailable"}[30m]' in burst["expr"]
    assert burst["expr"].endswith(">= 3") and burst["for"] == "5m" and burst["labels"]["severity"] == "warning"
    # Warnings stay out of the self-healing route (critical alerts reach NEXORA's /api/alerts).
    assert all(alerts[name]["labels"]["severity"] != "critical" for name in (
        "NexoraGenerationQueueSaturated", "NexoraRuntimeValidationFailures"))


def test_operations_dashboard_has_a_panel_for_each_new_metric():
    from scripts.render_operations_dashboard import build

    panels = {p["title"]: p for p in build()["panels"]}
    queue = panels["Generation queue depth"]["targets"][0]["expr"]
    validation = panels["Runtime validation results (1 h)"]["targets"][0]["expr"]
    assert queue == "max by (status) (nexora_generation_queue_depth)"
    assert validation == "sum by (result, stage) (increase(nexora_runtime_validation_total[1h]))"
