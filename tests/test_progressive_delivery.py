"""G7 / F4-2..F4-7: canary steps with observation and approval, multi-signal analysis, blue-green, and a
rollout abort that reaches NEXORA as an incident. Manifest structure plus the driver against a fake cluster."""
import copy
import json
from pathlib import Path
import re

import pytest
import yaml

from scripts import progressive_delivery as pd

ROOT = Path(__file__).resolve().parents[1]


def docs(path):
    return [d for d in yaml.safe_load_all((ROOT / path).read_text()) if d]


def by_kind(path):
    return {(d["kind"], d["metadata"]["name"]): d for d in docs(path)}


CANARY = by_kind("kubernetes/delivery/canary.yaml")
BLUEGREEN = by_kind("kubernetes/delivery/bluegreen.yaml")
ROLLOUT = CANARY[("Rollout", "canary-shop")]
STEPS = ROLLOUT["spec"]["strategy"]["canary"]["steps"]


def seconds(duration):
    return int(duration.rstrip("s"))


# ----------------------------------------------------------------------------- canary manifest


def test_canary_steps_observe_after_each_weight_and_wait_for_approval_before_100():
    weights = [s["setWeight"] for s in STEPS if "setWeight" in s]
    assert weights == [10, 25, 50, 100]
    for index, step in enumerate(STEPS):
        if "setWeight" in step:
            assert seconds(STEPS[index + 1]["pause"]["duration"]) > 0, "observation pause after every weight"
            assert STEPS[index + 2]["analysis"]["templates"] == [{"templateName": "canary-health"}]
            assert STEPS[index + 2]["analysis"]["args"] == [{"name": "canary-hash", "valueFrom": {"podTemplateHashValue": "Latest"}}]
    indefinite = [i for i, s in enumerate(STEPS) if "pause" in s and not s["pause"]]
    assert len(indefinite) == 1 and STEPS[indefinite[0] + 1] == {"setWeight": 100}, "human approval gates only 100 %"
    assert STEPS[indefinite[0] - 1].get("analysis"), "the 50 % analysis has passed before the gate"
    # A live run stays short: pauses plus four analyses (initialDelay + (count - 1) x interval).
    metrics = CANARY[("AnalysisTemplate", "canary-health")]["spec"]["metrics"]
    analysis = max(seconds(m["initialDelay"]) + (m["count"] - 1) * seconds(m["interval"]) for m in metrics)
    timed = sum(seconds(s["pause"]["duration"]) for s in STEPS if s.get("pause"))
    assert timed + 4 * analysis <= 5 * 60


def test_replica_count_is_the_smallest_that_represents_every_step_honestly():
    def shares(replicas):
        return [100 * pd.canary_pods(w, replicas) / replicas for w in (10, 25, 50, 100)]

    def honest(replicas):
        values = shares(replicas)
        return values == sorted(set(values)) and all(abs(v - w) <= 5 for v, w in zip(values, (10, 25, 50, 100)))

    replicas = ROLLOUT["spec"]["replicas"]
    assert replicas == 8 and honest(replicas) and not any(honest(n) for n in range(1, replicas))
    assert shares(replicas) == [12.5, 25, 50, 100]
    header = (ROOT / "kubernetes/delivery/canary.yaml").read_text().split("apiVersion")[0]
    assert "12.5 %" in header and "split by replica count" in header, "the achievable split is documented"
    quota = CANARY[("ResourceQuota", "delivery-budget")]["spec"]["hard"]
    rollouts = replicas + 2 + 2 * BLUEGREEN[("Rollout", "bluegreen-shop")]["spec"]["replicas"]  # surge + preview
    assert int(quota["pods"]) >= rollouts + 2, "both apps and their traffic generators fit the namespace quota"


def test_analysis_judges_success_latency_availability_and_memory_of_the_new_pods_only():
    metrics = {m["name"]: m for m in CANARY[("AnalysisTemplate", "canary-health")]["spec"]["metrics"]}
    assert set(metrics) == {"success-rate", "p95-latency", "availability", "memory-vs-limit"}
    assert metrics["success-rate"]["successCondition"] == "len(result) > 0 && result[0] >= 0.99"
    assert metrics["p95-latency"]["successCondition"] == "len(result) > 0 && result[0] < 0.3"
    assert metrics["availability"]["successCondition"] == "len(result) > 0 && result[0] >= 1"
    assert metrics["memory-vs-limit"]["successCondition"] == "len(result) > 0 && result[0] < 0.9"
    for metric in metrics.values():
        query = metric["provider"]["prometheus"]["query"]
        assert "{{args.canary-hash}}" in query and 'namespace="nexora-delivery"' in query
        assert metric["failureLimit"] <= 1 and metric["count"] >= 3
    availability = metrics["availability"]["provider"]["prometheus"]["query"]
    assert "kube_replicaset_status_ready_replicas" in availability and "kube_replicaset_spec_replicas" in availability
    memory = metrics["memory-vs-limit"]["provider"]["prometheus"]["query"]
    assert "container_memory_working_set_bytes" in memory and 'resource="memory"' in memory


# ----------------------------------------------------------------------------- blue-green manifest


def test_bluegreen_switches_active_only_after_analysis_and_human_promotion():
    rollout = BLUEGREEN[("Rollout", "bluegreen-shop")]
    strategy = rollout["spec"]["strategy"]["blueGreen"]
    assert strategy["activeService"] == "bluegreen-shop-active" and strategy["previewService"] == "bluegreen-shop-preview"
    assert strategy["autoPromotionEnabled"] is False
    assert strategy["prePromotionAnalysis"]["templates"] == [{"templateName": "bluegreen-health"}]
    canary = CANARY[("AnalysisTemplate", "canary-health")]["spec"]
    preview = BLUEGREEN[("AnalysisTemplate", "bluegreen-health")]["spec"]
    assert preview["args"] == canary["args"]
    assert [{**m, "initialDelay": None} for m in preview["metrics"]] == [{**m, "initialDelay": None} for m in canary["metrics"]]
    assert all(m["initialDelay"] == "45s" for m in preview["metrics"]), "a fresh preview needs two scrapes first"
    assert strategy["prePromotionAnalysis"]["args"][0]["valueFrom"] == {"podTemplateHashValue": "Latest"}
    for role in ("active", "preview"):
        service = BLUEGREEN[("Service", f"bluegreen-shop-{role}")]
        assert service["metadata"]["namespace"] == "nexora-delivery" and service["spec"]["selector"] == {"app": "bluegreen-shop"}
    assert rollout["metadata"]["namespace"] == "nexora-delivery"
    assert rollout["spec"]["template"]["metadata"]["labels"] == {"app": "bluegreen-shop"}
    assert BLUEGREEN[("PodMonitor", "bluegreen-shop")]["spec"]["podTargetLabels"] == ["rollouts-pod-template-hash"]
    traffic = BLUEGREEN[("Deployment", "bluegreen-traffic")]["spec"]["template"]["spec"]["containers"][0]["env"]
    assert set(traffic[0]["value"].split()) == {"http://bluegreen-shop-active:8000/", "http://bluegreen-shop-preview:8000/"}
    deploy = (ROOT / "deploy/gcp/deploy_on_vm.sh").read_text()
    assert deploy.index("kubernetes/delivery/canary.yaml") < deploy.index("kubernetes/delivery/bluegreen.yaml")
    assert "kubernetes/delivery/bluegreen.yaml" in (ROOT / "scripts/ci/policy_check.py").read_text()


# ----------------------------------------------------------------------------- abort -> incident


def abort_rule():
    rules = [r for d in docs("kubernetes/monitoring/operations-alerts.yaml") for g in d["spec"]["groups"] for r in g["rules"]]
    return next(r for r in rules if r.get("alert") == "NexoraRolloutAborted")


def evaluate(expr, series):
    """The rule's label handling on one scraped rollout_info series: nested label_replace(..., dst, "$1",
    src, "(.+)") (innermost first, which is also text order) then max by (...)."""
    labels = dict(series)
    for dst, src in (re.findall(r'"(\w+)", "\$1", "(\w+)", "\(\.\+\)"', expr)):
        if labels.get(src):
            labels[dst] = labels[src]
    keep = re.search(r"max by \(([^)]*)\)", expr).group(1).replace(" ", "").split(",")
    return {k: labels[k] for k in keep}


def route(labels):
    """Alertmanager's first matching child route (continue: false) or the root receiver."""
    config = yaml.safe_load((ROOT / "monitoring/prometheus/k3s-values.yaml").read_text())["alertmanager"]["config"]

    def matches(matcher):
        name, op, value = re.match(r'\s*(\w+)\s*(=~|=)\s*"?([^"]*)"?\s*$', matcher).groups()
        return re.fullmatch(value, labels.get(name, "")) if op == "=~" else labels.get(name) == value

    for child in config["route"].get("routes", []):
        if all(matches(m) for m in child["matchers"]):
            return child["receiver"], config
    return config["route"]["receiver"], config


def scraped(name, phase="Abort"):
    # As scraped by the controller's ServiceMonitor: target labels win, the Rollout's namespace is exported.
    return {"__name__": "rollout_info", "name": name, "phase": phase, "strategy": "canary", "namespace": "argo-rollouts",
            "exported_namespace": "nexora-delivery", "pod": "argo-rollouts-6c7b9d8f5d-k2x8q", "service": "argo-rollouts-metrics",
            "instance": "10.42.0.17:8090", "job": "argo-rollouts-metrics"}


def test_abort_alert_is_routed_to_nexora_and_correlates_to_the_rollout_workload():
    from backend.services.alert_service import correlation_key

    rule = abort_rule()
    # Live 1 Dec: this Argo Rollouts version reports an aborted rollout as phase="Abort" (never "Degraded"),
    # so a Degraded-only rule never fired for either the canary or the blue-green abort.
    assert 'rollout_info{phase=~"Abort|Degraded"}' in rule["expr"] and rule["labels"]["severity"] == "critical"
    assert "healing" not in rule["labels"], "an abort is an incident, not a self-healing target"
    labels = {**evaluate(rule["expr"], scraped("canary-shop")), **rule["labels"], "alertname": rule["alert"]}
    assert labels["namespace"] == "nexora-delivery" and labels["rollout"] == "canary-shop" and "pod" not in labels
    # Labels already honoured (no exported_namespace) give the same result.
    honoured = {k: v for k, v in scraped("canary-shop").items() if k != "exported_namespace"} | {"namespace": "nexora-delivery"}
    assert evaluate(rule["expr"], honoured)["namespace"] == "nexora-delivery"
    receiver, config = route(labels)
    webhook = next(r for r in config["receivers"] if r["name"] == receiver)["webhook_configs"][0]
    assert receiver == "nexora" and webhook["url"].endswith("/api/alerts")
    assert correlation_key(labels) == "nexora-delivery/canary-shop"
    assert correlation_key({"namespace": "nexora-delivery", "pod": "canary-shop-7f9c8d6b5d-x2k9p"}) == correlation_key(labels), \
        "the abort and the canary's pod alerts are one workload"
    blue = {**evaluate(rule["expr"], scraped("bluegreen-shop")), **rule["labels"], "alertname": rule["alert"]}
    assert correlation_key(blue) == "nexora-delivery/bluegreen-shop"


def test_abort_alert_creates_an_incident_through_the_alert_webhook(client, monkeypatch):
    from backend.core.config import settings
    from backend.core.database import get_db
    from backend.main import app
    from backend.models.tables import Incident, OperationalEvent
    from backend.services import healing_service

    monkeypatch.setattr(settings(), "healing_webhook_token", "hook")
    monkeypatch.setattr(healing_service, "schedule", lambda run_id: None)
    rule = abort_rule()
    labels = {**evaluate(rule["expr"], scraped("canary-shop")), **rule["labels"], "alertname": rule["alert"]}
    alert = {"status": "firing", "fingerprint": "abort1", "startsAt": "2026-12-01T00:00:00Z", "endsAt": "0001-01-01T00:00:00Z",
             "labels": labels, "annotations": {"summary": "Rollout nexora-delivery/canary-shop aborted"}}
    report = client.post("/api/alerts", json={"alerts": [alert]}, headers={"Authorization": "Bearer hook"}).json()
    assert len(report["created"]) == 1 and not report["healing_runs"]
    db = next(app.dependency_overrides[get_db]())
    event = db.query(OperationalEvent).filter_by(kind="NexoraRolloutAborted").one()
    assert event.correlation_key == "nexora-delivery/canary-shop" and event.severity == "critical"
    incident = db.get(Incident, event.incident_id)
    assert incident is not None and incident.application == "nexora-delivery/canary-shop"


# ----------------------------------------------------------------------------- driver against a fake cluster


def rollout_item(name, strategy, phase="Healthy", step=None, pause_conditions=None, stable="h1", current="h1",
                 paused=False, generation=3, observed=3, bluegreen_analysis=None, abort=False):
    status = {"phase": phase, "currentStepIndex": step, "stableRS": stable, "currentPodHash": current,
              "observedGeneration": str(observed), "updatedReplicas": 1, "replicas": 8, "abort": abort}
    if pause_conditions:
        status["pauseConditions"] = [{"reason": r} for r in pause_conditions]
    if bluegreen_analysis:
        status["blueGreen"] = {"prePromotionAnalysisRunStatus": {"status": bluegreen_analysis}}
    return {"metadata": {"name": name, "generation": generation},
            "spec": {"replicas": 8, "paused": paused, "strategy": copy.deepcopy(strategy)}, "status": status}


CANARY_STRATEGY = ROLLOUT["spec"]["strategy"]
BLUEGREEN_STRATEGY = BLUEGREEN[("Rollout", "bluegreen-shop")]["spec"]["strategy"]
GATE = next(i for i, s in enumerate(STEPS) if "pause" in s and not s["pause"])


def test_gate_is_the_indefinite_pause_or_a_passed_bluegreen_preview():
    assert pd.at_gate(rollout_item("canary-shop", CANARY_STRATEGY, "Paused", GATE, ["CanaryPauseStep"]))
    assert not pd.at_gate(rollout_item("canary-shop", CANARY_STRATEGY, "Paused", 1, ["CanaryPauseStep"])), "timed pause"
    assert not pd.at_gate(rollout_item("canary-shop", CANARY_STRATEGY, "Progressing", GATE))
    assert pd.at_gate(rollout_item("bluegreen-shop", BLUEGREEN_STRATEGY, "Paused", None, ["BlueGreenPause"],
                                   bluegreen_analysis="Successful"))
    assert not pd.at_gate(rollout_item("bluegreen-shop", BLUEGREEN_STRATEGY, "Paused", None, ["BlueGreenPause"],
                                       bluegreen_analysis="Running")), "approval never precedes the analysis verdict"
    assert [pd.declared_weight(STEPS, i) for i in (0, 2, 3, GATE, GATE + 1, len(STEPS))] == [10, 10, 25, 50, 100, 100]


class FakeKubectl:
    def __init__(self, items):
        self.items, self.calls = items, []

    def __call__(self, *args, stdin=None):
        self.calls.append(args)
        if args[:2] == ("get", "rollout"):
            return json.dumps(self.items.pop(0) if len(self.items) > 1 else self.items[0])
        return "{}"


def test_promote_unpauses_and_clears_pause_conditions_without_the_plugin(monkeypatch):
    fake = FakeKubectl([])
    monkeypatch.setattr(pd, "kubectl", fake)
    item = rollout_item("canary-shop", CANARY_STRATEGY, "Paused", GATE, ["CanaryPauseStep"], paused=True)
    assert pd.promote("canary-shop", item) == ["spec.paused=false", "status.pauseConditions=null"]
    spec, status = fake.calls
    assert spec[:3] == ("patch", "rollout", "canary-shop") and json.loads(spec[-1]) == {"spec": {"paused": False}}
    assert "--subresource=status" in status and json.loads(status[-1]) == {"status": {"pauseConditions": None}}
    running = rollout_item("canary-shop", CANARY_STRATEGY, "Progressing", 2)
    with pytest.raises(RuntimeError, match="never skips"):
        pd.promote("canary-shop", running)
    monkeypatch.setattr(pd, "kubectl", FakeKubectl([running]))
    assert pd.main(["--promote", "canary-shop"]) == 2, "approval cannot skip a running analysis"
    at_gate = FakeKubectl([rollout_item("bluegreen-shop", BLUEGREEN_STRATEGY, "Paused", None, ["BlueGreenPause"],
                                        bluegreen_analysis="Successful")])
    monkeypatch.setattr(pd, "kubectl", at_gate)
    assert pd.main(["--promote", "bluegreen-shop"]) == 0
    assert any("--subresource=status" in c for c in at_gate.calls)


def test_watch_ignores_stale_status_stops_at_the_gate_and_records_achieved_pods(monkeypatch):
    monkeypatch.setattr(pd, "pause", lambda s: None)
    stale = rollout_item("canary-shop", CANARY_STRATEGY, "Healthy", None, generation=4, observed=3)
    steps = [rollout_item("canary-shop", CANARY_STRATEGY, "Progressing", i, current="h2", generation=4, observed=4)
             for i in (0, 3, 6)]
    gate = rollout_item("canary-shop", CANARY_STRATEGY, "Paused", GATE, ["CanaryPauseStep"], current="h2",
                        generation=4, observed=4)
    monkeypatch.setattr(pd, "kubectl", FakeKubectl([stale, *steps, gate]))
    outcome = pd.watch("canary-shop", 60, stop_at_gate=True)
    assert outcome["phase"] == "Paused", "a stale Healthy (old generation) is not a promotion"
    assert [s["declared_weight"] for s in outcome["steps_seen"]] == [10, 25, 50, 50]
    aborted = rollout_item("canary-shop", CANARY_STRATEGY, "Degraded", 1, current="h3", abort=True)
    monkeypatch.setattr(pd, "kubectl", FakeKubectl([aborted]))
    result = pd.watch("canary-shop", 60)
    assert result["phase"] == "Aborted" and pd.max_declared_weight(result) == 10


def test_abort_alert_waits_for_the_firing_alert_of_that_rollout(monkeypatch):
    monkeypatch.setattr(pd, "pause", lambda s: None)
    answers = [{"data": {"alerts": [{"labels": {"alertname": "NexoraRolloutAborted", "rollout": "canary-shop",
                                                "namespace": "nexora-delivery"}, "state": "pending"}]}},
               {"data": {"alerts": [{"labels": {"alertname": "NexoraRolloutAborted", "rollout": "bluegreen-shop"}, "state": "firing"},
                                    {"labels": {"alertname": "NexoraRolloutAborted", "rollout": "canary-shop",
                                                "namespace": "nexora-delivery"}, "state": "firing"}]}}]
    calls = []

    def fake(*args, stdin=None):
        calls.append(args)
        return json.dumps(answers.pop(0))

    monkeypatch.setattr(pd, "kubectl", fake)
    found = pd.abort_alert("canary-shop", 60)
    assert found["state"] == "firing" and found["nexora_correlation_key"] == "nexora-delivery/canary-shop"
    assert calls[0][:2] == ("get", "--raw") and calls[0][2].endswith("/proxy/api/v1/alerts")


class FakeCanaryCluster:
    """A tiny Argo Rollouts controller: a good version climbs the steps to the approval gate and waits
    until promoted; a version with FAIL_RATE > 0 is aborted at the first analysis; returning to the
    stable template is an immediate rollback. Every `get rollout` advances one tick."""

    def __init__(self):
        self.stable, self.version, self.ticks, self.promoted, self.generation = "v1", "v1", 0, False, 1
        self.fail = False

    def hash(self, version):
        return "h" + str(abs(hash(version)) % 10 ** 8)

    def item(self):
        if self.version == self.stable:
            return rollout_item("canary-shop", CANARY_STRATEGY, "Healthy", len(STEPS), stable=self.hash(self.stable),
                                current=self.hash(self.version), generation=self.generation, observed=self.generation)
        self.ticks += 1
        common = {"stable": self.hash(self.stable), "current": self.hash(self.version), "generation": self.generation,
                  "observed": self.generation}
        if self.fail:
            if self.ticks < 2:
                return rollout_item("canary-shop", CANARY_STRATEGY, "Progressing", 2, **common)
            return rollout_item("canary-shop", CANARY_STRATEGY, "Degraded", 2, abort=True, **common)
        if not self.promoted:
            step = min(self.ticks * 3 - 3, GATE)
            conditions = ["CanaryPauseStep"] if step == GATE else None
            return rollout_item("canary-shop", CANARY_STRATEGY, "Paused" if conditions else "Progressing", step,
                                conditions, **common)
        self.stable = self.version
        return self.item()

    def __call__(self, *args, stdin=None):
        if args[:3] == ("get", "rollout", "canary-shop"):
            return json.dumps(self.item())
        if args[:2] == ("get", "rs"):
            return json.dumps({"items": [{"metadata": {"labels": {"rollouts-pod-template-hash": self.hash(v)}},
                                          "spec": {"template": {"spec": {"containers": [{"env": [{"name": "VERSION", "value": v}]}]}}}}
                                         for v in {self.stable, self.version}]})
        if args[:2] == ("get", "--raw"):
            return json.dumps({"data": {"alerts": [{"labels": {"alertname": "NexoraRolloutAborted", "rollout": "canary-shop",
                                                               "namespace": "nexora-delivery"}, "state": "firing"}]}})
        if args[:2] == ("get", "analysisruns"):
            return json.dumps({"items": []})
        if args[:3] == ("patch", "rollout", "canary-shop") and stdin:
            env = {e["name"]: e["value"] for e in json.loads(stdin)[0]["value"]}
            self.version, self.fail, self.ticks, self.promoted = env["VERSION"], env["FAIL_RATE"] != "0", 0, False
            self.generation += 1
            return "{}"
        if args[:3] == ("patch", "rollout", "canary-shop") and "--subresource=status" in args:
            self.promoted = True
            return "{}"
        raise AssertionError(args)


def test_canary_run_waits_at_the_gate_promotes_and_reports_the_abort_alert(monkeypatch, capsys):
    monkeypatch.setattr(pd, "pause", lambda s: None)
    cluster = FakeCanaryCluster()
    monkeypatch.setattr(pd, "kubectl", cluster)
    assert pd.main(["--mode", "canary", "--timeout", "60", "--alert-wait", "30"]) == 0
    verdict = json.loads(capsys.readouterr().out.strip().splitlines()[-1])["verdict"]["canary"]
    assert verdict["canary_held_at_approval_gate"] and verdict["gate_weight"] == 50
    assert verdict["good_version_promoted"] and verdict["bad_version_aborted"] and verdict["stable_kept_serving"]
    assert verdict["abort_alert_fired"] and verdict["bad_version_max_weight"] == 10
    assert verdict["achievable_split"] == {"10": "1/8 pods", "25": "2/8 pods", "50": "4/8 pods", "100": "8/8 pods"}
    assert cluster.stable.endswith("-good"), "the operator restore leaves the good version stable"


def test_abort_rule_selects_the_phases_the_controller_actually_reports():
    """Observed 1 Dec: rollout_info phase took Progressing, Paused, Abort and Completed; only an abort may fire."""
    expr = abort_rule()["expr"]
    selector = re.search(r'phase=~"([^"]+)"', expr).group(1)
    assert re.fullmatch(selector, "Abort") and re.fullmatch(selector, "Degraded")
    assert not any(re.fullmatch(selector, phase) for phase in ("Progressing", "Paused", "Completed", "Healthy"))
