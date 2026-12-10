"""F1-5: incident severity computed from evidence for every source, with its reason stored; FC-3: looping and
malformed model output become watchdog events that are visible and escalate like the others."""
import json

import pytest
from langchain_core.messages import AIMessage

from tests.test_self_healing import FakeCluster, _Same, evidence, healing, pod  # noqa: F401 (healing is a fixture)

AUTH = {"Authorization": "Bearer test-secret"}


def classify(**kwargs):
    from backend.services.severity import classify

    return classify(**kwargs)


def ready(**overrides):
    return pod(ready=True, waiting_reason="", restarts=0, last_terminated_reason="", **overrides)


# --------------------------------------------------------------------------- the classifier


def test_environment_comes_from_the_configured_namespaces_and_the_name():
    from backend.services.severity import environment

    assert [environment(n) for n in ("nexora", "shop-prod", "nexora-staging", "web-dev", "nexora-chaos",
                                     "nexora-validation", "payments", "", None)] == [
        "production", "production", "staging", "staging", "lab", "lab", "", "", ""]


@pytest.mark.parametrize("kwargs, severity, reason", [
    ({"namespace": "shop", "pods": [pod(ready=False, waiting_reason="")]}, "critical", "no Ready replica"),
    ({"namespace": "shop", "pods": [ready(), pod(pod="shop-2")]}, "critical", "crash loop (CrashLoopBackOff on shop-2)"),
    ({"namespace": "shop", "business_check": {"path": "quote/2", "status": 200, "matches": False}}, "critical",
     "returned a wrong answer"),
    ({"namespace": "shop", "business_check": {"path": "quote/2", "status": 503, "matches": False}}, "critical",
     "failed (HTTP 503)"),
    ({"namespace": "shop", "business_check": {"path": "quote/2", "status": None, "matches": False,
                                              "error": "timed out", "seconds": 10.0}}, "warning", "degraded latency"),
    ({"namespace": "shop", "metrics": {"cpu_throttled_ratio": 0.6}}, "warning", "CPU throttled in 60% of periods"),
    ({"namespace": "shop", "signals": {"slow_response": "x"}}, "warning", "degraded latency"),
    ({"namespace": "shop", "metrics": {"probe_success": 0}}, "critical", "endpoint down"),
    ({"namespace": "shop"}, "warning", "no impact evidence"),
])
def test_impact_evidence_sets_the_level_and_names_why(kwargs, severity, reason):
    result = classify(**kwargs)
    assert result["severity"] == severity and reason in result["reason"]
    assert result["reason"].startswith(severity + ": ")


def test_the_alert_label_is_an_input_not_the_only_word():
    labelled = classify(namespace="shop", labels=[("alert label", "critical")])
    assert labelled["severity"] == "critical" and labelled["reason"] == "critical: alert label critical"
    measured = classify(namespace="shop", labels=[("alert label", "info")],
                        business_check={"path": "quote/2", "status": 200, "matches": False})
    assert measured["severity"] == "critical", "an info label cannot hide a wrong business answer"
    assert "Also considered: alert label info" in measured["reason"]
    assert classify(namespace="shop", labels=[("alert label", "page-me")])["severity"] == "warning", "unknown labels ignored"


def test_production_raises_user_facing_degradation_and_staging_or_lab_lower_it():
    partial = [ready(), pod(pod="shop-2", waiting_reason="")]
    production = classify(namespace="nexora", pods=partial)
    assert production["severity"] == "critical" and "Production namespace nexora with user-facing impact" in production["reason"]
    throttled = classify(namespace="nexora", metrics={"cpu_throttled_ratio": 0.5})
    assert throttled["severity"] == "warning", "throttling is degradation, not an outage, even in production"
    staging = classify(namespace="nexora-staging", pods=[pod()])
    assert staging["severity"] == "warning" and "Staging namespace nexora-staging: lowered from critical to warning" in staging["reason"]
    lab = classify(namespace="nexora-chaos", signals={"cpu_throttled": "x"})
    assert lab["severity"] == "info" and lab["environment"] == "lab"


@pytest.mark.parametrize("branch, category, severity, reason", [
    ("feature/x", "test_failure", "info", "a quality gate rejected the change (test_failure); only branch feature/x"),
    ("main", "test_failure", "warning", "main is not releasable"),
    ("feature/x", "network", "warning", "CI infrastructure failure (network)"),
    (None, "security_gate", "warning", "branch unknown"),
])
def test_ci_failures_are_judged_by_what_failed_and_where(branch, category, severity, reason):
    result = classify(kind="ci_failed", branch=branch, ci_category=category, labels=[("watchdog check", "critical")])
    assert result["severity"] == severity and reason in result["reason"]
    assert "watchdog check" not in result["reason"], "for CI the run's own evidence replaces the declared level"


# --------------------------------------------------------------------------- every source


def test_an_alert_opened_incident_weighs_label_evidence_and_namespace(client, monkeypatch):
    from backend.core.config import settings
    from backend.models.tables import Incident
    from tests.test_watchdog import alert, db_session

    monkeypatch.setattr(settings(), "healing_webhook_token", "hook")
    hook = {"Authorization": "Bearer hook"}
    staged = alert("NexoraRepeatedRestarts", fingerprint="s", namespace="nexora-staging", deployment="shop")
    down = alert("NexoraEndpointDown", fingerprint="d", namespace="nexora", deployment="nexora-frontend")
    down["labels"]["severity"] = "info"
    client.post("/api/alerts", json={"alerts": [staged, down]}, headers=hook)
    rows = {row.application: row for row in db_session().query(Incident)}
    staging = rows["nexora-staging/shop"]
    assert staging.severity == "warning" and staging.severity_reason == (
        "critical: alert label critical. Staging namespace nexora-staging: lowered from critical to warning")
    production = rows["nexora/nexora-frontend"]
    assert production.severity == "critical", "the probe-measured outage outranks a mislabelled alert"
    assert "NexoraEndpointDown: blackbox probe: the endpoint is down" in production.severity_reason
    assert "alert label info" in production.severity_reason


def test_a_watchdog_incident_carries_its_severity_reason(client):
    from backend.models.tables import Incident
    from backend.services import watchdog
    from tests.test_watchdog import db_session

    db = db_session()
    failing = lambda: {"passed": False, "checks": [{"name": "quote", "passed": False}]}  # noqa: E731
    watchdog.cycle(db, {"selftest"}, run_selftest=failing)
    incident = db.query(Incident).one()
    assert incident.severity == "critical"
    assert "NEXORA's functional self-test (its business check) failed" in incident.severity_reason
    assert "watchdog check critical" in incident.severity_reason


def test_a_failed_feature_branch_ci_run_is_info_and_main_is_a_warning(client):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace

    from backend.models.tables import Incident
    from backend.services import watchdog
    from tests.test_watchdog import db_session

    now = datetime.now(timezone.utc)

    def run(run_id, branch):
        return {"id": run_id, "status": "completed", "conclusion": "failure", "head_branch": branch,
                "display_title": "change", "created_at": (now - timedelta(minutes=9)).isoformat(),
                "updated_at": (now - timedelta(minutes=2)).isoformat(), "html_url": "u", "head_sha": "f" * 40}

    runs = {"workflow_runs": [run(61, "feature/q"), run(62, "main")]}
    db = db_session()
    watchdog.cycle(db, {"ci"}, github=SimpleNamespace(request=lambda method, path, params=None: runs))
    rows = {row.application: row for row in db.query(Incident)}
    assert rows["ci/feature/q"].severity == "info" and "only branch feature/q is blocked" in rows["ci/feature/q"].severity_reason
    assert rows["ci/main"].severity == "warning" and "main is not releasable" in rows["ci/main"].severity_reason


def test_a_healing_incident_uses_the_alert_label_and_the_measured_evidence(client, healing, monkeypatch):  # noqa: F811
    from backend.core.database import get_db
    from backend.main import app
    from backend.models.tables import Incident, OperationalEvent
    from backend.services.rag_service import deterministic_diagnosis

    monkeypatch.setattr(healing, "diagnose", lambda log, past=(): {**deterministic_diagnosis(log), "similar_incidents": []})
    monkeypatch.setattr(healing, "exists", lambda cluster, namespace, deployment: True)
    db = next(app.dependency_overrides[get_db]())
    (run,) = healing.detect(db, [{"labels": {"namespace": "nexora-chaos", "deployment": "shop",
                                             "alertname": "NexoraHealingCPUThrottled"}}], trigger="alert")
    db.add(OperationalEvent(source="alertmanager", kind="NexoraHealingCPUThrottled", key="t" * 64, severity="warning",
                            correlation_key="nexora-chaos/shop", summary="throttled", healing_run_id=run.id))
    db.commit()
    item = evidence([ready()])
    item["metrics"] = {"cpu_throttled_ratio": 0.7}
    healing.process(run.id, factory=lambda: _Same(db), cluster=FakeCluster(item))
    db.refresh(run)
    incident = db.get(Incident, run.incident_id)
    assert incident.severity == "info", "CPU throttling (warning) in the chaos lab, one level lower"
    assert incident.severity_reason.startswith("warning: CPU throttled in 70% of periods")
    assert "alert label warning" in incident.severity_reason and "Lab namespace nexora-chaos" in incident.severity_reason


def test_a_ci_failure_posted_for_diagnosis_gets_its_severity_from_the_stb5_record(client, monkeypatch):
    from backend.api import diagnostics
    from backend.models.tables import Incident
    from backend.services.rag_service import deterministic_diagnosis
    from tests.test_watchdog import db_session

    monkeypatch.setattr(diagnostics, "diagnose", lambda log, past=(): {**deterministic_diagnosis(log), "similar_incidents": []})
    record = {"schema_version": 1, "step": "pytest", "exit_code": 1, "category": "network", "attempts": 1}
    posted = client.post("/api/diagnose", json={"log": json.dumps(record) + "\nConnection reset by peer"},
                         headers=AUTH).json()
    plain = client.post("/api/diagnose", json={"log": "ModuleNotFoundError: No module named 'x'"}, headers=AUTH).json()
    db = db_session()
    ci = db.get(Incident, posted["incident_id"])
    assert ci.severity == "warning" and "CI infrastructure failure (network)" in ci.severity_reason
    pasted = db.get(Incident, plain["incident_id"])
    assert pasted.severity == "unknown" and pasted.severity_reason == "", "a pasted log carries no impact evidence"


def test_the_migration_adds_the_reason_column_to_an_existing_database(tmp_path):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect, text

    from backend.core.config import ROOT
    from backend.core.migrations import HEAD, upgrade

    engine = create_engine("sqlite:///" + str(tmp_path / "nexora.db"))
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    with engine.connect() as connection:
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "0009_multi_tenant_access")
    with engine.begin() as connection:
        if "severity_reason" in {c["name"] for c in inspect(connection).get_columns("incidents")}:
            connection.execute(text("ALTER TABLE incidents DROP COLUMN severity_reason"))
    upgrade(engine)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD
        assert "severity_reason" in {c["name"] for c in inspect(connection).get_columns("incidents")}
    engine.dispose()


# --------------------------------------------------------------------------- FC-3: model output anomalies


@pytest.fixture
def anomalies(monkeypatch):
    from backend.services import llm_service

    llm_service._anomalies.clear()
    yield llm_service
    llm_service._anomalies.clear()


def fake_ollama(monkeypatch, llm_service, respond):
    """ChatOllama replaced by a function of its settings; no network, no model. A stand-in module, so the test
    also runs where langchain_ollama is not installed (the CI lock does not include it)."""
    import sys
    from types import SimpleNamespace

    monkeypatch.setattr(llm_service, "model_profile", lambda url, model: None)
    monkeypatch.setitem(sys.modules, "langchain_ollama",
                        SimpleNamespace(ChatOllama=lambda **settings: (lambda prompt: respond(settings))))


def test_a_loop_recovered_by_the_repeat_penalty_retry_is_recorded(monkeypatch, anomalies):
    calls = []

    def respond(settings):
        calls.append(settings.get("repeat_penalty"))
        if settings.get("repeat_penalty") is None:
            raise ValueError("model stopped: repeat limit reached")
        return AIMessage(content='{"summary": "ok"}', response_metadata={"done_reason": "stop"})

    fake_ollama(monkeypatch, anomalies, respond)
    assert anomalies.complete_json("x", {}, model_name="m1") == {"summary": "ok"}
    assert calls == [None, 1.1]
    (item,) = anomalies.output_anomalies(60)
    assert (item["kind"], item["model"], item["recovered"]) == ("loop", "m1", True)


def test_a_loop_the_retry_cannot_fix_and_malformed_output_are_recorded_as_not_recovered(monkeypatch, anomalies):
    fake_ollama(monkeypatch, anomalies, lambda settings: (_ for _ in ()).throw(ValueError("repeat limit")))
    with pytest.raises(ValueError):
        anomalies.complete_json("x", {}, model_name="m1")
    fake_ollama(monkeypatch, anomalies, lambda settings: AIMessage(content="not json {", response_metadata={}))
    with pytest.raises(ValueError):
        anomalies.complete_json("x", {}, model_name="m1")
    fake_ollama(monkeypatch, anomalies, lambda settings: AIMessage(content='{"a"', response_metadata={"done_reason": "length"}))
    with pytest.raises(anomalies.OutputTruncated):
        anomalies.complete_json("x", {}, model_name="m1")
    assert [(a["kind"], a["recovered"], a["detail"]) for a in anomalies.output_anomalies(60)] == [
        ("loop", False, "the repeat-penalty retry failed too: ValueError"),
        ("malformed", False, "output is not valid JSON"),
        ("malformed", False, "output truncated at the output token limit")]


def test_a_diagnosis_that_fails_its_schema_is_recorded_and_falls_back_to_rules(monkeypatch, anomalies):
    from backend.services import rag_service

    monkeypatch.setattr(rag_service, "retrieve", lambda query: [])
    monkeypatch.setattr(rag_service, "complete_json", lambda *a, **k: {"summary": "x"})
    result = rag_service.diagnose("OOMKilled exit code 137")
    assert result["engine"] == "deterministic" and result["confidence"] == "confirmed"
    (item,) = anomalies.output_anomalies(60)
    assert item["kind"] == "malformed" and "schema" in item["detail"]


def anomaly(kind="loop", recovered=True, model="qwen", detail="recovered by the repeat-penalty retry"):
    return {"at": 0, "kind": kind, "model": model, "recovered": recovered, "detail": detail}


def test_a_recovered_loop_is_a_visible_watchdog_event_that_escalates_only_when_it_repeats(client, anomalies):
    from backend.models.tables import Incident, OperationalEvent
    from backend.services import watchdog
    from tests.test_watchdog import db_session

    db = db_session()
    watchdog.cycle(db, {"model_output"}, anomalies=[anomaly()])
    event = db.query(OperationalEvent).filter_by(kind="model_output_loop").one()
    assert event.status == "firing" and event.correlation_key == "nexora/ollama" and event.incident_id is None
    assert "1 recovered by the repeat-penalty retry, 0 not" in event.summary
    watchdog.cycle(db, {"model_output"}, anomalies=[anomaly()] * watchdog.LOOP_ESCALATE)
    db.refresh(event)
    assert event.status == "escalated" and event.incident_id
    incident = db.get(Incident, event.incident_id)
    assert incident.category == "model_output_loop" and incident.confidence == "confirmed"
    assert incident.severity == "warning" and "AI output degraded" in incident.severity_reason
    watchdog.cycle(db, {"model_output"}, anomalies=[])
    db.refresh(event)
    assert event.status == "resolved", "a window without anomalies clears the event"


def test_an_unrecovered_loop_or_malformed_output_escalates_at_once(client, anomalies):
    from backend.models.tables import OperationalEvent
    from backend.services import watchdog
    from tests.test_watchdog import db_session

    db = db_session()
    escalations = []
    watchdog.cycle(db, {"model_output"}, escalate=lambda db, event, finding: escalations.append(finding.check),
                   anomalies=[anomaly(recovered=False, detail="the repeat-penalty retry failed too: ValueError"),
                              anomaly("malformed", False, detail="output is not valid JSON")])
    assert sorted(escalations) == ["model_output_loop", "model_output_malformed"]
    assert {e.status for e in db.query(OperationalEvent)} == {"escalated"}
    malformed = db.query(OperationalEvent).filter_by(kind="model_output_malformed").one()
    assert "it was rejected, never used" in malformed.summary


def test_the_watchdog_reads_the_anomalies_the_model_calls_recorded(client, anomalies):
    from backend.models.tables import OperationalEvent
    from backend.services import watchdog
    from tests.test_watchdog import db_session

    anomalies.note_output_anomaly("loop", "qwen", True, "recovered by the repeat-penalty retry")
    db = db_session()
    watchdog.cycle(db, {"model_output"})
    assert db.query(OperationalEvent).filter_by(kind="model_output_loop").one().evidence_json["model"] == "qwen"


def test_a_ci_failure_severity_uses_the_classified_category_from_its_evidence(client, monkeypatch):
    """The CI-failure finding carries the STB-5 record under "classification"; its category sets the severity."""
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace

    from backend.models.tables import Incident
    from backend.services import watchdog
    from tests.test_watchdog import db_session

    now = datetime.now(timezone.utc)
    run = {"id": 71, "status": "completed", "conclusion": "failure", "head_branch": "feature/net",
           "display_title": "change", "created_at": (now - timedelta(minutes=9)).isoformat(),
           "updated_at": (now - timedelta(minutes=2)).isoformat(), "html_url": "u", "head_sha": "e" * 40}
    detail = {"run_id": 71, "workflow": "NEXORA CI", "failed_steps": [{"job": "verify", "step": "Install"}],
              "classification": {"category": "network", "step": "pip-install", "exit_code": 1},
              "artifact": "ci-evidence-71", "failure_class": "infrastructure", "sources": {}}
    from backend.services import ci_runs

    monkeypatch.setattr(ci_runs, "failure_detail", lambda *args, **kwargs: detail)
    db = db_session()
    watchdog.cycle(db, {"ci"}, github=SimpleNamespace(request=lambda method, path, params=None: {"workflow_runs": [run]}))
    row = next(r for r in db.query(Incident) if r.application == "ci/feature/net")
    assert row.severity == "warning" and "CI infrastructure failure (network)" in row.severity_reason
