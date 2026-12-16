"""Rollout trial summary: confusion matrix, Wilson intervals, class accuracy, recovery kept apart from downtime."""

import json
from pathlib import Path

import pytest

from scripts.summarize_rollout_trials import evaluate, load, report, summarize, wilson

ROOT = Path(__file__).resolve().parents[1]
HISTORICAL = ROOT / "docs/research/rollout-trials/20261124T170837Z"


def test_wilson_matches_reference_values():
    assert wilson(3, 5) == [0.2307, 0.8824]
    assert wilson(0, 15) == [0.0, 0.2039]
    assert wilson(15, 15) == [0.7961, 1.0]
    assert wilson(0, 0) is None


def trial(n, scenario, expected, decision, cls, correct, recovery=None, availability=None, ready=None):
    return {"trial": n, "scenario": scenario, "expected_outcome": expected, "decision": decision,
            "classifier": {"failure_class": cls}, "class_correct": correct, "recovery": recovery,
            "availability": availability or {"measured": False}, "time_to_ready_seconds": ready}


ROWS = [
    trial(0, "healthy", "accept", "accept", "healthy", True, ready=8.0),
    trial(1, "healthy", "accept", "reject", "startup_timeout", False, ready=97.0,
          recovery={"verified": True, "recovery_seconds": 120.0}),
    trial(2, "crash", "reject", "reject", "crash_loop_backoff", True,
          recovery={"verified": True, "recovery_seconds": 10.0},
          availability={"measured": True, "downtime_seconds": 0.0}),
    trial(3, "crash", "reject", "reject", "application_crash", True,
          recovery={"verified": True, "recovery_seconds": 14.0},
          availability={"measured": True, "downtime_seconds": 1.5}),
    trial(4, "readiness", "reject", "reject", "startup_timeout", False,
          recovery={"verified": False, "recovery_seconds": None}),
    trial(5, "image_pull", "reject", "accept", "healthy", False,
          recovery={"verified": True, "recovery_seconds": None}),
]


def test_confusion_matrix_and_rates():
    result = evaluate(ROWS)
    assert result["confusion_matrix"] == {"healthy_accepted": 1, "healthy_rejected": 1, "faulty_accepted": 1,
                                          "faulty_rejected": 3}
    assert result["false_rejection_rate"] == {"count": 1, "n": 2, "rate": 0.5, "wilson_95": wilson(1, 2)}
    assert result["false_acceptance_rate"] == {"count": 1, "n": 4, "rate": 0.25, "wilson_95": wilson(1, 4)}


def test_per_scenario_class_accuracy():
    scenarios = evaluate(ROWS)["per_scenario"]
    assert scenarios["crash"]["class_accuracy"]["rate"] == 1.0
    assert scenarios["crash"]["predicted_classes"] == {"crash_loop_backoff": 1, "application_crash": 1}
    assert scenarios["readiness"]["class_accuracy"]["count"] == 0
    assert scenarios["healthy"]["decision_correct"] == 1 and scenarios["healthy"]["n"] == 2


def test_recovery_is_not_downtime():
    result = evaluate(ROWS)
    # Verified recoveries of rejected candidates only (trial 4 was not verified; trial 5 was a false acceptance).
    assert result["recovery_duration"]["n"] == 3 and result["recovery_duration"]["mean_seconds"] == 48.0
    assert result["downtime"]["trials_with_availability_probe"] == 2
    assert result["downtime"]["mean_seconds"] == 0.75
    assert result["healthy_time_to_ready"]["n"] == 2


def test_downtime_is_not_reported_without_a_probe():
    rows = [dict(row, availability={"measured": False}) for row in ROWS]
    assert evaluate(rows)["downtime"].startswith("not measured")


def test_jsonl_run_directory(tmp_path):
    run = tmp_path / "20261215T101010Z"
    run.mkdir()
    (run / "run.json").write_text(json.dumps({"run_id": "20261215T101010Z", "deadline_mode": "production_phased"}))
    (run / "trials.jsonl").write_text("".join(json.dumps(row) + "\n" for row in ROWS))
    result = report(run)
    assert result["run_id"] == "20261215T101010Z" and result["run"]["deadline_mode"] == "production_phased"
    assert result["evaluation"]["trials"] == 6
    assert load(run / "trials.jsonl")[1] == ROWS


@pytest.mark.skipif(not (HISTORICAL / "table-iv-observed.json").exists(), reason="historical evidence not present")
def test_historical_run_reproduces_its_recorded_summary_and_adds_rates():
    result = report(HISTORICAL / "table-iv-observed.json")
    evaluation = result.pop("evaluation")
    assert result == json.loads((HISTORICAL / "table-iv-summary.json").read_text())
    assert result == summarize(json.loads((HISTORICAL / "table-iv-observed.json").read_text()))
    assert evaluation["confusion_matrix"] == {"healthy_accepted": 2, "healthy_rejected": 3, "faulty_accepted": 0,
                                              "faulty_rejected": 15}
    assert evaluation["false_rejection_rate"]["wilson_95"] == [0.2307, 0.8824]
    assert evaluation["false_acceptance_rate"]["wilson_95"] == [0.0, 0.2039]
    assert evaluation["downtime"].startswith("not measured")
    assert evaluation["per_scenario"]["healthy"]["class_accuracy"].startswith("not recorded")
