"""The pure parts of the rollout trial harness (scripts/measure_rollout_trials.py), with fakes: no cluster."""

import json
import threading

import pytest

from backend.services import rollout_classifier as rc
from scripts import measure_rollout_trials as trials
from tests.rollout_fixtures import converged, event, pod, rolling, snapshot, deployment, terminated

TEMPLATE = {"metadata": {"labels": {"app": "rollout-trial"}},
            "spec": {"containers": [{"name": "app", "image": "fixture:1", "env": [{"name": "KEEP", "value": "1"}]}]}}


def test_schedule_is_seeded_and_complete():
    order = trials.schedule(["healthy", "readiness", "crash", "image_pull"], 5, 42)
    assert order == trials.schedule(["healthy", "readiness", "crash", "image_pull"], 5, 42)
    assert sorted(order) == sorted(["healthy", "readiness", "crash", "image_pull"] * 5)
    assert order != trials.schedule(["healthy", "readiness", "crash", "image_pull"], 5, 7)


def test_defaults_use_production_deadlines_and_the_legacy_deadline_needs_a_flag():
    args = trials.parse_args([])
    assert not args.legacy_12s_deadline and args.scenarios == list(trials.DEFAULT_SCENARIOS)
    assert args.output_root == trials.OUTPUT_ROOT and args.image_pull_policy == "IfNotPresent"
    assert trials.parse_args(["--legacy-12s-deadline"]).legacy_12s_deadline
    with pytest.raises(SystemExit):
        trials.parse_args(["--scenarios", "healthy,meteor"])


@pytest.mark.parametrize("kind", sorted(trials.SCENARIOS))
def test_each_fault_changes_only_the_candidate(kind):
    candidate = trials.inject_fault(TEMPLATE, kind, marker="20261215T000000Z-3", pull_policy="IfNotPresent")
    assert TEMPLATE["spec"]["containers"][0] == {"name": "app", "image": "fixture:1",
                                                 "env": [{"name": "KEEP", "value": "1"}]}  # original untouched
    app = candidate["spec"]["containers"][0]
    assert candidate["metadata"]["annotations"]["nexora.ai/trial"] == "20261215T000000Z-3"
    assert app["startupProbe"] == trials.STARTUP_PROBE
    assert {"name": "KEEP", "value": "1"} in app["env"]
    env = {e["name"]: e["value"] for e in app["env"]}
    if kind == "readiness":
        assert env["FAULT"] == "readiness"
    elif kind == "slow_start":
        assert env["SLOW_START"] == "60"
    elif kind == "crash":
        assert "ModuleNotFoundError" in app["command"][-1]
    elif kind == "image_pull":
        assert app["image"].startswith("registry.invalid/") and app["imagePullPolicy"] == "Always"
    elif kind == "oom":
        assert app["resources"]["limits"]["memory"] == "64Mi"
    elif kind == "unschedulable":
        assert candidate["spec"]["nodeSelector"]
    else:
        assert app["image"] == "fixture:1" and "FAULT" not in env


def test_legacy_candidates_match_the_historical_run():
    candidate = trials.inject_fault(TEMPLATE, "healthy", marker="m", startup_probe=False)
    assert "startupProbe" not in candidate["spec"]["containers"][0]


def test_container_facts_report_start_restarts_and_observed_cache():
    observed = snapshot(deployment(), [pod(restarts=2, last_state=terminated("Error", 1))], [
        event("Pulled", 'Container image "fixture:1" already present on machine', type_="Normal")])
    facts = trials.container_facts(observed)
    assert facts == {"container_started_at": "2026-12-15T10:00:05Z", "restart_count": 2, "image_cache_observed": "present"}
    pulled = snapshot(deployment(), [pod()], [event("Pulled", 'Successfully pulled image "fixture:1" in 3.2s',
                                                    type_="Normal")])
    assert trials.container_facts(pulled)["image_cache_observed"] == "pulled"
    assert trials.container_facts(converged())["image_cache_observed"] == "unknown"
    assert trials.container_facts(None) == {"container_started_at": None, "restart_count": 0,
                                            "image_cache_observed": "unknown"}


def test_downtime_counts_failed_samples_only():
    samples = [(0.0, True), (0.5, False), (1.0, False), (1.5, True), (2.0, False)]
    assert trials.downtime(samples, 0.5) == {"downtime_seconds": 1.5, "longest_outage_seconds": 1.0}
    assert trials.downtime([(0.0, True), (0.5, True)], 0.5) == {"downtime_seconds": 0.0, "longest_outage_seconds": 0.0}
    assert trials.downtime([], 0.5)["downtime_seconds"] == 0.0


def test_availability_probe_samples_until_stopped():
    answers = iter([True, False, False] + [True] * 1000)
    with trials.AvailabilityProbe(lambda: next(answers), interval=0.001) as probe:
        while len(probe.samples) < 5:
            threading.Event().wait(0.001)
    report = probe.report()
    assert report["measured"] and report["samples"] >= 5 and report["failed_samples"] == 2


def test_availability_probe_counts_errors_as_failures():
    def check():
        raise ConnectionError("proxy refused")

    with trials.AvailabilityProbe(check, interval=0.001) as probe:
        while len(probe.samples) < 2:
            threading.Event().wait(0.001)
    assert probe.report()["failed_samples"] == probe.report()["samples"]


def test_inference_load_is_bounded_and_counted():
    calls = []
    guard = threading.Lock()

    def send():
        with guard:
            calls.append(1)
            fail = len(calls) % 3 == 0
        if fail:
            raise RuntimeError("model busy")

    with trials.InferenceLoad(send, concurrency=3, max_requests=9) as load:
        while load.sent < 9:
            threading.Event().wait(0.001)
    report = load.report()
    assert report["requests_sent"] == 9 == len(calls)
    assert report["requests_ok"] + report["requests_failed"] == 9 and report["requests_failed"] == 3
    assert report["enabled"] and report["concurrency"] == 3


def test_run_writer_never_overwrites(tmp_path):
    writer = trials.RunWriter(tmp_path, "20261215T101010Z")
    writer.write_config({"run_id": "20261215T101010Z"})
    writer.append({"trial": 0})
    writer.append({"trial": 1})
    writer.complete({"trials": 2})
    lines = (tmp_path / "20261215T101010Z" / "trials.jsonl").read_text().splitlines()
    assert [json.loads(line)["trial"] for line in lines] == [0, 1]
    with pytest.raises(FileExistsError):
        trials.RunWriter(tmp_path, "20261215T101010Z")
    with pytest.raises(FileExistsError):
        writer.write_config({})
    with pytest.raises(FileExistsError):
        writer.complete({})


def record(kind, decision, failure_class, **kwargs):
    defaults = dict(trial=0, kind=kind, run_id="r", decision=decision,
                    classification={"failure_class": failure_class, "message": "", "evidence": [], "phase": None},
                    timings={"started": 3.0, "ready": 6.0, "decided": 21.0} if decision == "accept" else {"decided": 9.0},
                    snapshot=converged(), deadlines={"startup_seconds": 90}, legacy=False,
                    options={"image_pull_policy": "IfNotPresent", "image_cache": "warm", "resource_profile": "test"})
    defaults.update(kwargs)
    return trials.build_record(**defaults)


def test_record_layout_for_a_correct_acceptance():
    row = record("healthy", "accept", rc.HEALTHY)
    assert row["expected_outcome"] == "accept" and row["decision_correct"] and row["class_correct"]
    assert row["time_to_ready_seconds"] == 6.0 and row["time_to_ready_source"] == "verification"
    assert row["inference_load"] == {"enabled": False} and row["availability"] == {"measured": False}
    assert row["deadline_mode"] == "production_phased" and row["resource_profile"] == "test"
    json.dumps(row)


def test_record_layout_for_a_false_rejection_with_observed_ready_time():
    row = record("healthy", "reject", rc.STARTUP_TIMEOUT, time_to_ready=97.5,
                 time_to_ready_source="post_rejection_observation", legacy=True)
    assert not row["decision_correct"] and not row["class_correct"]
    assert row["time_to_ready_seconds"] == 97.5 and row["deadline_mode"] == "legacy_single_12s"


def test_record_layout_for_faults():
    crash = record("crash", "reject", rc.CRASH_LOOP_BACKOFF)
    assert crash["decision_correct"] and crash["class_correct"] and crash["time_to_ready_seconds"] is None
    wrong_class = record("readiness", "reject", rc.STARTUP_TIMEOUT)
    assert wrong_class["decision_correct"] and not wrong_class["class_correct"]
    accepted_fault = record("image_pull", "accept", rc.HEALTHY)
    assert not accepted_fault["decision_correct"]


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_observe_until_ready_measures_a_rejected_healthy_candidate():
    clock = Clock()

    class Kube:
        def rollout_snapshot(self, name):
            if clock.now < 40:
                return rolling(started=clock.now > 20, ready=False)
            return converged()

    seconds, snap = trials.observe_until_ready(Kube(), "x", 0.0, 180, clock=clock, sleep=clock.sleep)
    assert seconds == 40 and snap["deployment"]["status"]["readyReplicas"] == 1


def test_observe_until_ready_is_bounded():
    clock = Clock()

    class Kube:
        def rollout_snapshot(self, name):
            raise ConnectionError("down")

    assert trials.observe_until_ready(Kube(), "x", 0.0, 30, clock=clock, sleep=clock.sleep) == (None, None)
    assert clock.now >= 30
