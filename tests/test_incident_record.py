"""Structured incident record (spec 11): filled from measured evidence, outcome-labelled, filterable by
metadata, and bounded by retention."""
import copy
from datetime import timedelta

from tests.test_self_healing import AUTH, DIGEST, FakeCluster, evidence, healing, pod, run_to_validation  # noqa: F401


def real_diagnosis(monkeypatch, healing):  # noqa: F811 (pytest fixture)
    from backend.services.rag_service import deterministic_diagnosis

    monkeypatch.setattr(healing, "diagnose", lambda log, past=(): {**deterministic_diagnosis(log), "similar_incidents": list(past)})


def oom_cluster(**kwargs):
    item = evidence([pod(last_terminated_reason="OOMKilled", ready=False)])
    item["metrics"] = {"memory_limit_ratio": 0.99, "restarts_15m": 4.0}
    item["events"] = [{"type": "Warning", "reason": "BackOff", "object": "shop-1", "message": "Back-off restarting"}]
    return FakeCluster(item, **kwargs)


def test_a_healed_run_leaves_a_complete_trusted_record(client, healing, monkeypatch):  # noqa: F811 (pytest fixture)
    from backend.models.tables import Incident
    from backend.services.incident_service import summary

    real_diagnosis(monkeypatch, healing)
    cluster = oom_cluster()
    db, run = run_to_validation(client, healing, cluster)
    incident = db.get(Incident, run.incident_id)
    assert incident.application == "nexora-chaos/shop"
    # No Ready replica is an outage (critical); the chaos lab is not production, so one level lower, with the reason.
    assert incident.severity == "warning"
    assert incident.severity_reason.startswith("critical: no Ready replica: user-facing outage")
    assert "Lab namespace nexora-chaos: lowered from critical to warning" in incident.severity_reason
    assert incident.category == "oom_killed" and incident.confidence == "confirmed"
    assert incident.image_digest == DIGEST and incident.deployment_version == "revision 1"
    assert incident.metrics_json["memory_limit_ratio"] == 0.99 and incident.events_json[0]["reason"] == "BackOff"
    healing.Cluster = lambda: cluster
    client.post(f"/api/healing/runs/{run.id}/approve", json={"content_hash": run.content_hash}, headers=AUTH)
    db.refresh(incident)
    record = summary(incident)
    assert record["trusted"] is True and record["recovery_seconds"] is not None and record["recovery_seconds"] >= 0
    assert "restored the service; verified by" in record["lessons_learned"] and record["category"] == "oom_killed"


def test_a_failed_fix_is_labelled_and_never_trusted(client, healing, monkeypatch):  # noqa: F811 (pytest fixture)
    from backend.models.tables import Incident
    from backend.services.incident_service import summary

    real_diagnosis(monkeypatch, healing)
    cluster = oom_cluster(verification_passes=False)
    db, run = run_to_validation(client, healing, cluster)
    healing.Cluster = lambda: cluster
    client.post(f"/api/healing/runs/{run.id}/approve", json={"content_hash": run.content_hash}, headers=AUTH)
    record = summary(db.get(Incident, run.incident_id))
    assert record["trusted"] is False and record["outcome"] == "fix deployed then rolled back"
    assert "did not restore the service (failed: functional_health)" in record["lessons_learned"]


def test_degraded_but_serving_is_a_warning(healing):  # noqa: F811 (pytest fixture)
    item = evidence([pod(ready=True, waiting_reason="", restarts=1), pod(pod="shop-2", ready=False)])
    run = type("Run", (), {"namespace": "nexora-chaos", "deployment": "shop"})()
    assert healing.incident_record(run, item, {"signals": {}})["severity"] == "warning"


def _incident(db, text, category, trusted=False):
    from backend.services import incident_service

    row = incident_service.record(db, signal=text, diagnosis={"summary": text, "possible_causes": [text]})
    incident_service.enrich(db, row, category=category)
    if trusted:
        incident_service.update(db, row, validation_status="passed", deployment_status="deployed")
    return row


def test_similarity_search_filters_on_metadata(client):
    from backend.core.database import get_db
    from backend.main import app
    from backend.services import incident_service

    db = next(app.dependency_overrides[get_db]())
    oom = _incident(db, "container OOMKilled memory limit exceeded exit 137", "oom_killed", trusted=True)
    other = _incident(db, "container OOMKilled memory limit exceeded exit 137 again", "crash_loop")
    every = {i["incident_id"] for i in incident_service.similar(db, "OOMKilled memory limit exit 137", k=5)}
    assert {oom.id, other.id} <= every
    only = incident_service.similar(db, "OOMKilled memory limit exit 137", k=5, where={"category": "oom_killed"})
    assert [i["incident_id"] for i in only] == [oom.id]
    trusted = incident_service.similar(db, "OOMKilled memory", k=5, where={"$and": [{"category": "crash_loop"}, {"trusted": True}]})
    assert trusted == []
    listed = client.get("/api/incidents", params={"category": "crash_loop"}, headers=AUTH).json()
    assert [i["incident_id"] for i in listed] == [other.id]
    assert client.get("/api/incidents", params={"category": "Robert'); DROP"}, headers=AUTH).status_code == 422


def test_retention_removes_stale_records_from_sql_and_the_index(client):
    from backend.core.database import get_db
    from backend.main import app
    from backend.models.tables import Incident, now
    from backend.services import incident_service

    db = next(app.dependency_overrides[get_db]())
    stale = _incident(db, "ImagePullBackOff manifest unknown registry", "image_pull")
    kept_trusted = _incident(db, "disk full no space left on device", "disk_full", trusted=True)
    ancient_trusted = _incident(db, "syntax error in main module", "syntax_error", trusted=True)
    fresh = _incident(db, "probe failed readiness 503", "probe_failed")
    for row, days in [(stale, 120), (kept_trusted, 120), (ancient_trusted, 400)]:
        row.updated_at = now() - timedelta(days=days)
    db.flush()
    assert incident_service.prune(db, untrusted_days=90, trusted_days=365) == 2
    remaining = {row.id for row in db.query(Incident)}
    assert kept_trusted.id in remaining and fresh.id in remaining
    assert stale.id not in remaining and ancient_trusted.id not in remaining
    hits = incident_service.similar(db, "ImagePullBackOff manifest unknown registry", k=5)
    assert stale.id not in [h["incident_id"] for h in hits]


def test_unknown_or_invalid_record_fields_are_refused(client):
    import pytest

    from backend.core.database import get_db
    from backend.main import app
    from backend.services import incident_service

    db = next(app.dependency_overrides[get_db]())
    row = _incident(db, "x happened in the service", "unknown")
    with pytest.raises(ValueError):
        incident_service.enrich(db, row, password="x")
    with pytest.raises(ValueError):
        incident_service.enrich(db, row, severity="apocalyptic")
    incident_service.enrich(db, row, events=[{"message": "token=abc123secret leaked"}] * 15)
    assert len(row.events_json) == 10 and "abc123secret" not in str(row.events_json)
    assert copy.deepcopy(row.events_json) == row.events_json
