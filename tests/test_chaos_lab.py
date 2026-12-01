"""Chaos lab protocol and safety: explicit approval, isolation check, one run at a time, baseline always
restored (also on SIGTERM), cleanup verified, bounded waits, and a report with real statistics."""
import copy
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"scripts/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TEMPLATE = {"spec": {"containers": [{"name": "app", "image": "r/validation@sha256:" + "a" * 64,
                                     "env": [{"name": "CHAOS_MODE", "value": "none"}],
                                     "resources": {"limits": {"cpu": "250m", "memory": "128Mi"}}}]}}


@pytest.fixture
def lab(monkeypatch, tmp_path):
    lab = load("chaos_lab")
    state = {"template": copy.deepcopy(TEMPLATE), "patches": [], "answer": (True, '{"quantity":2,"total":20}')}
    monkeypatch.setattr(lab, "LOCK", str(tmp_path / "chaos.lock"))
    monkeypatch.setattr(lab, "validate_environment", lambda: [])
    monkeypatch.setattr(lab, "deployment", lambda: {"spec": {"template": copy.deepcopy(state["template"])}})
    monkeypatch.setattr(lab, "set_template", lambda t: (state["patches"].append(copy.deepcopy(t)), state.update(template=t)))
    monkeypatch.setattr(lab, "healthy", lambda timeout=180: True)
    monkeypatch.setattr(lab, "business_answer", lambda: state["answer"])
    monkeypatch.setattr(lab.signal, "signal", lambda *a: None)
    lab.state = state
    return lab


def mode(template):
    return {e["name"]: e["value"] for e in template["spec"]["containers"][0]["env"]}.get("CHAOS_MODE")


def test_nothing_is_injected_without_explicit_confirmation(lab, tmp_path, capsys):
    assert lab.main(["--faults", "oom", "--report", str(tmp_path / "r.json")]) == 0
    assert lab.state["patches"] == [] and json.loads(capsys.readouterr().out)["injected"] is False
    with pytest.raises(SystemExit):
        lab.main(["--faults", "rm-rf", "--confirm"])


def test_overlapping_experiments_are_refused(lab, tmp_path):
    import fcntl

    holder = open(lab.LOCK, "w")
    fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with pytest.raises(SystemExit, match="refusing to overlap"):
        lab.main(["--faults", "oom", "--confirm", "--report", str(tmp_path / "r.json")])
    assert lab.state["patches"] == []


def test_a_non_isolated_target_is_refused(lab, monkeypatch, tmp_path):
    monkeypatch.setattr(lab, "validate_environment", lambda: ["namespace is not restricted"])
    with pytest.raises(SystemExit, match="not the isolated lab"):
        lab.main(["--faults", "oom", "--confirm", "--report", str(tmp_path / "r.json")])
    assert lab.state["patches"] == []


def test_sigterm_mid_experiment_restores_the_baseline_and_writes_the_report(lab, monkeypatch, tmp_path):
    def interrupted(kind, baseline, approve, timeout):
        lab.inject(kind, baseline)
        raise lab.Interrupted(143)

    monkeypatch.setattr(lab, "experiment", interrupted)
    with pytest.raises(SystemExit):
        lab.main(["--faults", "oom", "--confirm", "--report", str(tmp_path / "r.json")])
    assert mode(lab.state["patches"][-2]) == "oom" and mode(lab.state["patches"][-1]) == "none"
    report = json.loads((tmp_path / "r.json").read_text())
    assert report["results"][0]["error"] == "interrupted" and report["results"][0]["cleanup_verified"] is True


def test_report_records_baseline_results_cleanup_and_statistics(lab, monkeypatch, tmp_path):
    times = iter([60, 80, 100, 120])
    monkeypatch.setattr(lab, "experiment", lambda kind, b, a, t: {
        "fault": kind, "detected": True, "time_to_detect_s": next(times), "diagnosis_names_cause": True,
        "remediation_correct": True, "status_after_validation": "awaiting_approval", "recovered": True,
        "time_to_recover_s": 300, "recalled_incidents": 1})
    assert lab.main(["--faults", "oom,bad-env", "--repeat", "2", "--approve", "--confirm",
                     "--report", str(tmp_path / "r.json")]) == 0
    report = json.loads((tmp_path / "r.json").read_text())
    assert report["environment"]["baseline"]["business_answer"].endswith('"total":20}')
    assert len(report["results"]) == 4 and all(r["cleanup_verified"] for r in report["results"])
    summary = report["summary"]
    assert summary["time_to_detect_s"] == {"n": 4, "mean": 90.0, "median": 90.0, "stdev": 25.8, "p90": 120, "min": 60, "max": 120}
    assert summary["second_round_recalled_memory"] == 2 and summary["cleanup_verified"] == 4


def test_a_failed_cleanup_is_reported_not_hidden(lab, monkeypatch, tmp_path):
    monkeypatch.setattr(lab, "experiment", lambda kind, b, a, t: {"fault": kind, "detected": True, "time_to_detect_s": 1})
    answers = iter([(True, '{"total":20}'), (False, '{"total":19}')])
    monkeypatch.setattr(lab, "business_answer", lambda: next(answers))
    lab.main(["--faults", "oom", "--confirm", "--report", str(tmp_path / "r.json")])
    assert json.loads((tmp_path / "r.json").read_text())["results"][0]["cleanup_verified"] is False


def test_every_fault_has_an_expected_remediation_and_diagnosis_words():
    lab = load("chaos_lab")
    for fault in ["oom", "crash-after-rollout", "bad-image", "bad-env", "cpu-throttle", "slow-response"]:
        kind, words = lab.EXPECTED[fault]
        assert words and (kind is None or kind in {"rollback", "increase_memory", "increase_cpu"})
        template = copy.deepcopy(TEMPLATE)
        calls = []
        lab.set_template = calls.append
        lab.inject(fault, template)
        assert calls and calls[0] != template


def test_failure_matrix_shares_the_lock_and_restores_on_sigterm():
    matrix = load("failure_matrix")
    assert matrix.LOCK == load("chaos_lab").LOCK
    with pytest.raises(SystemExit):
        matrix.on_signal(15, None)


def test_client_waits_long_enough_for_an_approval_and_a_rollout():
    """Live 1 Dec: a 60 s client timeout aborted the run while the approval was still verifying."""
    import subprocess

    lab = load("chaos_lab")
    assert lab.APPROVE_TIMEOUT >= 180 + 60 + 60

    def slow(*args, **kwargs):
        assert kwargs["timeout"] > 180, "the subprocess must outlive kubectl's own --timeout"
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    lab.kubectl = slow
    assert lab.healthy(180) is False


def test_metrics_count_only_measured_values_not_the_presence_of_the_metrics_line():
    assert load("chaos_lab").measured({"a": "unavailable", "b": None}) == 0
    assert load("chaos_lab").measured({"a": 0.97, "b": 0, "c": "unavailable", "d": True}) == 2
    assert load("chaos_lab").measured(None) == 0
