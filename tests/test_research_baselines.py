"""Research baselines B/C/D/E: switchable at runtime, persisted, recorded per healing run, and each one removes
exactly the features it must (C: no runbooks, no incident memory; D: no metrics, business check, measured-cause
headline or later signatures; B: no self-healing at all)."""
import json

import pytest

from tests.test_chaos_lab import lab  # noqa: F401 (fixture)
from tests.test_healing_evidence import WRONG, lab_evidence
from tests.test_self_healing import AUTH, FakeCluster, _Same, evidence, healing, pod  # noqa: F401 (healing is a fixture)

DRAFT = {"summary": "The pod is failing its readiness probe", "possible_causes": ["probe misconfigured"],
         "evidence_line_numbers": [1], "recommended_checks": ["x"], "corrective_actions": ["x"], "uncertainty": "x"}
PAST = [{"summary": "earlier oom", "root_cause": "memory", "fix": "more memory", "outcome": "resolved", "occurrences": 2,
         "trusted": True},
        {"summary": "earlier crash", "root_cause": "env", "outcome": "unverified", "trusted": False}]


class Doc:
    metadata, page_content = {"source": "runbooks/oom.md"}, "Raise the memory limit"


# --------------------------------------------------------------------------- API and persistence


def test_baseline_defaults_to_e_and_only_an_operator_can_change_it(client, monkeypatch):
    from backend.core.config import settings

    monkeypatch.setattr(settings(), "access_users_json", json.dumps({
        "dev": {"role": "developer", "token": "dev-token"}, "ops": {"role": "operator", "token": "ops-token"}}))
    assert client.get("/api/research/baseline").status_code == 401
    assert client.put("/api/research/baseline", json={"baseline": "C"}).status_code == 401
    developer = {"Authorization": "Bearer dev-token"}
    assert client.get("/api/research/baseline", headers=developer).status_code == 403
    assert client.put("/api/research/baseline", json={"baseline": "C"}, headers=developer).status_code == 403
    initial = client.get("/api/research/baseline", headers=AUTH).json()
    assert initial["baseline"] == "E" and initial["source"] == "configuration"
    changed = client.put("/api/research/baseline", json={"baseline": "c"}, headers={"Authorization": "Bearer ops-token"})
    assert changed.status_code == 200 and changed.json()["baseline"] == "C" and changed.json()["updated_by"] == "ops"
    assert changed.json()["features"]["runbooks"] is False and changed.json()["features"]["memory"] is False
    stored = client.get("/api/research/baseline", headers=AUTH).json()
    assert stored["baseline"] == "C" and stored["source"] == "database"
    refused = client.put("/api/research/baseline", json={"baseline": "A"}, headers=AUTH)
    assert refused.status_code == 422 and "human operator" in refused.json()["detail"]
    assert client.put("/api/research/baseline", json={"baseline": "Z"}, headers=AUTH).status_code == 422
    assert client.get("/api/research/baseline", headers=AUTH).json()["baseline"] == "C", "a refused value changes nothing"


def test_baseline_survives_a_backend_restart_and_the_migration_adds_its_table(tmp_path):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect, text
    from sqlalchemy.orm import Session

    from backend.core.config import ROOT
    from backend.core.migrations import HEAD, upgrade
    from backend.services import research

    engine = create_engine("sqlite:///" + str(tmp_path / "nexora.db"))
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    with engine.connect() as connection:
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "0006_vulnerability_scans")
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE platform_settings"))  # a database from the previous release
    upgrade(engine)
    assert "platform_settings" in inspect(engine).get_table_names()
    with engine.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD == "0007_research_baseline"
    with Session(engine) as db:
        assert research.current(db) == "E"
        research.set_baseline(db, "D", "ops")
    engine.dispose()
    restarted = create_engine("sqlite:///" + str(tmp_path / "nexora.db"))
    upgrade(restarted)
    with Session(restarted) as db:
        assert research.current(db) == "D"
    restarted.dispose()


# --------------------------------------------------------------------------- healing runs


class Recorder(FakeCluster):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.evidence_calls = []

    def evidence(self, namespace, name, **kwargs):
        self.evidence_calls.append(kwargs)
        item = super().evidence(namespace, name)
        # Like Cluster.evidence: a disabled source is absent ({} / None), never queried.
        item["metrics"] = {"restarts_15m": 3.0} if kwargs.get("metrics", True) else {}
        item["business_check"] = WRONG if kwargs.get("business_check", True) else None
        return item


def start(client, healing, baseline, cluster, calls, monkeypatch):  # noqa: F811
    from backend.core.database import get_db
    from backend.main import app
    from backend.services import incident_service, research

    def diagnose(log, past=(), **kwargs):
        calls.append({"log": log, "past": list(past), **kwargs})
        return {"summary": "Container killed for exceeding its memory limit", "possible_causes": ["x"], "evidence": [],
                "recommended_checks": ["x"], "corrective_actions": ["x"], "uncertainty": "x", "references": [],
                "similar_incidents": list(past)}

    recalled = []
    monkeypatch.setattr(healing, "diagnose", diagnose)
    monkeypatch.setattr(incident_service, "similar", lambda db, signal, **kw: recalled.append(signal) or list(PAST))
    db = next(app.dependency_overrides[get_db]())
    research.set_baseline(db, baseline, "test")
    (run,) = healing.detect(db, [{"labels": {"namespace": "nexora-chaos", "deployment": "shop", "alertname": "manual"}}],
                            trigger="manual")
    healing.process(run.id, factory=lambda: _Same(db), cluster=cluster)
    db.refresh(run)
    return db, run, recalled


def test_e_is_unchanged_and_every_run_records_its_baseline(client, healing, monkeypatch):  # noqa: F811
    calls, cluster = [], Recorder(evidence([pod(last_terminated_reason="OOMKilled")]))
    db, run, recalled = start(client, healing, "E", cluster, calls, monkeypatch)
    assert cluster.evidence_calls == [{}], "E collects evidence exactly as before"
    assert calls[0].keys() == {"log", "past"} and calls[0]["past"] == PAST and recalled
    assert "business check" in calls[0]["log"] and "metrics (Prometheus)" in calls[0]["log"]
    assert run.evidence_json["research_baseline"] == "E" and run.status == "awaiting_approval"
    listed = client.get("/api/healing/runs", headers=AUTH).json()[0]
    assert listed["research_baseline"] == "E"
    assert client.get(f"/api/healing/runs/{run.id}", headers=AUTH).json()["evidence"]["research_baseline"] == "E"


def test_d_drops_metrics_and_business_evidence_but_keeps_memory(client, healing, monkeypatch):  # noqa: F811
    calls, cluster = [], Recorder(evidence([pod(last_terminated_reason="OOMKilled")]))
    db, run, recalled = start(client, healing, "D", cluster, calls, monkeypatch)
    assert cluster.evidence_calls == [{"metrics": False, "business_check": False}], "the sources are not even queried"
    assert run.evidence_json["metrics"] == {} and run.evidence_json["business_check"] is None
    assert "business check" not in calls[0]["log"] and "metrics (Prometheus)" not in calls[0]["log"]
    assert calls[0]["baseline"] == "D" and calls[0]["past"] == PAST and recalled, "incident memory is kept"
    assert run.evidence_json["research_baseline"] == "D"
    assert run.status == "awaiting_approval" and run.plan_json["kind"] == "increase_memory", "planning still runs"


def test_c_recalls_nothing_but_still_plans_and_validates(client, healing, monkeypatch):  # noqa: F811
    calls, cluster = [], Recorder(evidence([pod(last_terminated_reason="OOMKilled")]))
    db, run, recalled = start(client, healing, "C", cluster, calls, monkeypatch)
    assert recalled == [] and calls[0]["past"] == [] and calls[0]["baseline"] == "C"
    assert cluster.evidence_calls == [{"metrics": False, "business_check": False}]
    assert run.evidence_json["research_baseline"] == "C"
    assert run.status == "awaiting_approval" and run.plan_json["kind"] == "increase_memory" and cluster.clones


def test_b_skips_immediately_without_diagnosis_or_cluster_access(client, healing, monkeypatch):  # noqa: F811
    from backend.models.tables import Incident

    class Untouchable:
        def __getattr__(self, name):
            raise AssertionError(f"baseline B must not touch the cluster ({name})")

    calls = []
    db, run, recalled = start(client, healing, "B", Untouchable(), calls, monkeypatch)
    assert run.status == "skipped_baseline" and run.resolved_at is not None
    assert calls == [] and recalled == [] and run.incident_id is None and db.query(Incident).count() == 0
    assert run.evidence_json == {"research_baseline": "B"} and not run.plan_json
    assert client.get(f"/api/healing/runs/{run.id}", headers=AUTH).json()["research_baseline"] == "B"


def test_the_baseline_is_read_per_run_not_cached(client, healing, monkeypatch):  # noqa: F811
    from backend.services import research

    calls = []
    db, first, _ = start(client, healing, "B", FakeCluster(evidence([pod()])), calls, monkeypatch)
    research.set_baseline(db, "C", "test")
    second = healing.detect(db, [{"labels": {"namespace": "nexora-chaos", "deployment": "other", "alertname": "manual"}}],
                            trigger="manual")[0]
    healing.process(second.id, factory=lambda: _Same(db), cluster=Recorder(evidence([pod()])))
    db.refresh(second)
    assert first.status == "skipped_baseline" and second.evidence_json["research_baseline"] == "C" and calls


# --------------------------------------------------------------------------- diagnosis switches


@pytest.fixture
def model(monkeypatch):
    from backend.services import rag_service

    seen = {"payloads": [], "queries": []}

    def complete_json(prompt, payload, schema, **kwargs):
        seen["payloads"].append(payload)
        return dict(DRAFT)

    monkeypatch.setattr(rag_service, "complete_json", complete_json)
    monkeypatch.setattr(rag_service, "retrieve", lambda q: seen["queries"].append(q) or [Doc()])
    return seen


def test_c_sends_the_model_no_references_and_no_past_incidents(model):
    from backend.services import rag_service

    result = rag_service.diagnose("pod/shop-1 waiting=CrashLoopBackOff\nMemoryError", PAST, baseline="C")
    payload = model["payloads"][0]
    assert model["queries"] == [], "no runbook retrieval in C"
    assert payload["references"] == []
    assert payload["trusted_past_incidents"] == [] and payload["unverified_past_incidents"] == []
    assert result["references"] == [] and result["similar_incidents"] == [] and result["research_baseline"] == "C"


def test_d_keeps_runbooks_and_memory_but_the_model_headline_stands(model):
    from backend.services import rag_service
    from backend.services.healing_service import evidence_log

    log = evidence_log(lab_evidence(business=WRONG))  # a measured cause the model's headline misses
    result = rag_service.diagnose(log, PAST, baseline="D")
    payload = model["payloads"][0]
    assert model["queries"] and payload["references"] == [{"source": "runbooks/oom.md", "excerpt": "Raise the memory limit"}]
    assert len(payload["trusted_past_incidents"]) == 1 and len(payload["unverified_past_incidents"]) == 1
    assert result["summary"] == DRAFT["summary"] and result["headline_source"] == "model"
    assert result["deterministic_findings"] == [] and result["research_baseline"] == "D"
    complete = rag_service.diagnose(log, PAST, baseline="E")
    assert complete["headline_source"] == "measurement", "E keeps the measured-cause override"


@pytest.mark.parametrize("line, name", [
    ("CPU throttling: 80% of CPU periods throttled by the container limit", "cpu_throttled"),
    ("business check GET /quote/2: HTTP None; expected /x/; no answer within 10.0 s: (error: timed out)", "slow_response"),
])
def test_d_and_c_ignore_the_later_slow_and_cpu_signatures(model, line, name):
    from backend.services import rag_service

    log = "Deployment nexora-chaos/shop is unhealthy\n" + line
    assert name in rag_service.diagnose(log, (), baseline="E")["signals"]
    for baseline in ("D", "C"):
        result = rag_service.diagnose(log, (), baseline=baseline)
        assert name not in result["signals"] and result["headline_source"] == "model"
    assert name not in rag_service.deterministic_diagnosis(log, exclude=rag_service.baseline_features("D")[1])["signals"]


# --------------------------------------------------------------------------- chaos lab


def test_baseline_a_is_refused_as_needing_a_human(lab, tmp_path):  # noqa: F811
    with pytest.raises(SystemExit, match="requires a human operator"):
        lab.main(["--baseline", "A", "--faults", "oom", "--confirm", "--report", str(tmp_path / "r.json")])
    assert lab.state["research"] == [] and lab.state["patches"] == []
    with pytest.raises(SystemExit, match="unknown baseline"):
        lab.main(["--baseline", "F", "--faults", "oom", "--confirm"])


@pytest.mark.parametrize("failure", ["exception", "unhealthy", "sigterm"])
def test_the_lab_always_restores_e(lab, monkeypatch, tmp_path, failure):  # noqa: F811
    if failure == "exception":
        monkeypatch.setattr(lab, "deployment", lambda: (_ for _ in ()).throw(RuntimeError("kubectl vanished")))
        expected = RuntimeError
    elif failure == "unhealthy":
        lab.state["answer"] = (False, '{"total":19}')
        expected = SystemExit
    else:
        def interrupted(kind, baseline, approve, timeout):
            raise lab.Interrupted(143)

        monkeypatch.setattr(lab, "experiment", interrupted)
        expected = SystemExit
    with pytest.raises(expected):
        lab.main(["--baseline", "C", "--faults", "oom", "--confirm", "--report", str(tmp_path / "r.json")])
    assert lab.state["research"] == ["C", "E"]


def test_c_d_e_reports_record_the_baseline_and_flag_a_mixed_up_run(lab, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(lab, "experiment", lambda kind, b, a, t: {"fault": kind, "detected": True,
                                                                  "research_baseline": "E" if kind == "bad-env" else "D"})
    lab.main(["--baseline", "d", "--faults", "oom,bad-env", "--confirm", "--report", str(tmp_path / "r.json")])
    report = json.loads((tmp_path / "r.json").read_text())
    assert report["environment"]["research_baseline"] == "D" and report["configuration"]["research_baseline"] == "D"
    oom, bad_env = report["results"]
    assert "error" not in oom and "not comparable" in bad_env["error"]
    assert lab.state["research"] == ["D", "E"]


def test_b_waits_for_kubernetes_alone_and_names_the_report_after_the_baseline(lab, monkeypatch, tmp_path):  # noqa: F811
    from datetime import datetime, timezone

    clock = {"t": 1000.0}
    monkeypatch.setattr(lab.time, "time", lambda: clock["t"])
    monkeypatch.setattr(lab.time, "sleep", lambda s: clock.update(t=clock["t"] + s))
    # healthy baseline before the injection, then the outage, then Kubernetes' own recovery
    answers = iter([(True, '{"total":20}'), (False, "crash"), (False, "crash"), (True, '{"total":20}')])
    calls = []

    def api(method, path, body=None, timeout=60):
        calls.append((method, path, body))
        if path == "/api/research/baseline":
            lab.state["research"].append(body["baseline"])
            return {"baseline": body["baseline"], "features": {"self_healing": body["baseline"] != "B"}}
        assert (method, path) == ("GET", "/api/healing/runs"), "B never approves or polls a healing run"
        moment = datetime.fromtimestamp(1020, timezone.utc).isoformat()
        return [{"namespace": lab.NAMESPACE, "deployment": lab.NAME, "detected_at": moment, "status": "skipped_baseline"}]

    monkeypatch.setattr(lab, "api", api)
    written = {}
    monkeypatch.setattr(lab, "write_report", lambda path, report: written.update(path=path, report=report))

    def business():
        return next(answers, (True, '{"total":20}'))

    monkeypatch.setattr(lab, "business_answer", business)
    lab.experiment = lambda *a: pytest.fail("B must not run the NEXORA experiment")
    assert lab.main(["--baseline", "B", "--faults", "oom", "--confirm"]) == 0
    assert "/chaos-B-" in written["path"]
    result = written["report"]["results"][0]
    assert result["recovered"] is True and result["fault_manifested"] is True and result["time_to_recover_s"] == 15
    assert result["run_statuses"] == ["skipped_baseline"] and result["nexora_acted"] is False
    assert written["report"]["environment"]["research_baseline"] == "B"
    assert written["report"]["summary"]["time_to_recover_s"]["n"] == 1
    assert lab.state["research"] == ["B", "E"]
    assert not any(path.endswith("/approve") for _, path, _ in calls)


def test_b_reports_no_recovery_when_the_window_closes_and_no_outage_when_nothing_broke(lab, monkeypatch):  # noqa: F811
    clock = {"t": 0.0}
    monkeypatch.setattr(lab.time, "time", lambda: clock["t"])
    monkeypatch.setattr(lab.time, "sleep", lambda s: clock.update(t=clock["t"] + s))
    monkeypatch.setattr(lab, "set_template", lambda t: None)
    monkeypatch.setattr(lab, "api", lambda *a, **k: [])
    monkeypatch.setattr(lab, "business_answer", lambda: (False, "still broken"))
    broken = lab.kubernetes_only("oom", json.loads(json.dumps(lab.state["template"])), 60)
    assert broken["recovered"] is False and broken["time_to_recover_s"] is None and broken["detected"] is False
    monkeypatch.setattr(lab, "business_answer", lambda: (True, '{"total":20}'))
    fine = lab.kubernetes_only("cpu-throttle", json.loads(json.dumps(lab.state["template"])), 60)
    assert fine["recovered"] is None and fine["fault_manifested"] is False
