"""Summarize observed controller trials without manufacturing unmeasured baselines.

Input is either a run directory or trials.jsonl written by scripts/measure_rollout_trials.py, or the single JSON
report of the 24 November 2026 harness (e.g. docs/research/rollout-trials/20261124T170837Z/table-iv-observed.json).

The evaluation reports the confusion matrix (healthy accepted / healthy rejected / faulty accepted / faulty
rejected), the false rejection rate (healthy candidates rejected) and false acceptance rate (faulty candidates
accepted) with Wilson 95% score intervals, per-scenario class accuracy, and two separate durations:
recovery (patch until the previous release was restored and verified) and downtime (only for trials whose
Service availability was actually polled; never inferred from recovery).
"""

import argparse
import json
import math
import statistics
from pathlib import Path

Z95 = 1.959963984540054


def summarize(data):
    """The historical summary of a 24 November-format report (kept unchanged for its documented numbers)."""
    trials = data["trials"]
    faults = [t for t in trials if t["scenario"] != "healthy"]

    def timing(rows):
        values = [t["recovery_seconds"] for t in rows if t.get("verified") and "recovery_seconds" in t]
        return {
            "n": len(values),
            "mean_seconds": statistics.mean(values) if values else None,
            "sample_sd_seconds": statistics.stdev(values) if len(values) > 1 else None,
        }

    return {
        "run_id": data["run_id"],
        "scope": data["scope"],
        "classification": {"correct": sum(t["classification_correct"] for t in trials), "total": len(trials)},
        "healthy_acceptance": {
            "accepted": sum(t["observed"] == "healthy" for t in trials if t["scenario"] == "healthy"),
            "total": sum(t["scenario"] == "healthy" for t in trials),
        },
        "verified_fault_recovery": {"success": sum(bool(t.get("verified")) for t in faults), "total": len(faults)},
        "recovery": timing(faults),
        "by_fault": {
            name: timing([t for t in faults if t["scenario"] == name])
            for name in sorted({t["scenario"] for t in faults})
        },
        "unmeasured": [
            "Matched unguarded/conventional/manual baselines",
            "Representative generated-app static pass rate",
            "Representative image leakage rate",
            "Service-outage MTTR",
            "Composite diagnostic score",
        ],
        "uncertainty": "Sample standard deviation across individual recovery trials; not a confidence interval or variation across independent experiment runs.",
    }


def wilson(successes, n, z=Z95):
    """Wilson score interval for a binomial proportion; None when there are no trials."""
    if n == 0:
        return None
    p = successes / n
    denominator = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denominator
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denominator
    return [round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)]


def rate(k, n):
    return {"count": k, "n": n, "rate": round(k / n, 4) if n else None, "wilson_95": wilson(k, n)}


def normalize(trial):
    """One trial in the current layout. 24 November rows carry only scenario and healthy/failed."""
    if "decision" in trial:
        return trial
    return {
        "trial": trial["trial"],
        "scenario": trial["scenario"],
        "expected_outcome": "accept" if trial["scenario"] == "healthy" else "reject",
        "decision": "accept" if trial["observed"] == "healthy" else "reject",
        "classifier": None,
        "class_correct": None,
        "recovery": {"verified": bool(trial.get("verified")), "recovery_seconds": trial.get("recovery_seconds")}
        if "recovery" in trial else None,
        "availability": {"measured": False},
    }


def describe(values):
    if not values:
        return {"n": 0, "mean_seconds": None, "sample_sd_seconds": None, "median_seconds": None,
                "min_seconds": None, "max_seconds": None}
    return {
        "n": len(values),
        "mean_seconds": round(statistics.mean(values), 4),
        "sample_sd_seconds": round(statistics.stdev(values), 4) if len(values) > 1 else None,
        "median_seconds": round(statistics.median(values), 4),
        "min_seconds": round(min(values), 4),
        "max_seconds": round(max(values), 4),
    }


def evaluate(rows):
    rows = [normalize(t) for t in rows]
    healthy = [t for t in rows if t["expected_outcome"] == "accept"]
    faulty = [t for t in rows if t["expected_outcome"] == "reject"]
    matrix = {
        "healthy_accepted": sum(t["decision"] == "accept" for t in healthy),
        "healthy_rejected": sum(t["decision"] == "reject" for t in healthy),
        "faulty_accepted": sum(t["decision"] == "accept" for t in faulty),
        "faulty_rejected": sum(t["decision"] == "reject" for t in faulty),
    }
    per_scenario = {}
    for name in sorted({t["scenario"] for t in rows}):
        group = [t for t in rows if t["scenario"] == name]
        classified = [t for t in group if t.get("class_correct") is not None]
        predicted = {}
        for t in classified:
            label = (t.get("classifier") or {}).get("failure_class")
            predicted[label] = predicted.get(label, 0) + 1
        per_scenario[name] = {
            "n": len(group),
            "decision_correct": sum(t["decision"] == t["expected_outcome"] for t in group),
            "class_accuracy": rate(sum(bool(t["class_correct"]) for t in classified), len(classified))
            if classified else "not recorded (no classifier result in these trials)",
            "predicted_classes": predicted,
        }
    recovered = [t["recovery"]["recovery_seconds"] for t in rows
                 if t["decision"] == "reject" and (t.get("recovery") or {}).get("verified")
                 and (t.get("recovery") or {}).get("recovery_seconds") is not None]
    measured = [t for t in rows if (t.get("availability") or {}).get("measured")]
    ready = [t["time_to_ready_seconds"] for t in healthy if t.get("time_to_ready_seconds") is not None]
    return {
        "trials": len(rows),
        "confusion_matrix": matrix,
        "false_rejection_rate": rate(matrix["healthy_rejected"], len(healthy)),
        "false_acceptance_rate": rate(matrix["faulty_accepted"], len(faulty)),
        "per_scenario": per_scenario,
        "healthy_time_to_ready": describe(ready) if ready else "not measured",
        "recovery_duration": {
            **describe(recovered),
            "definition": "Patch until the restored previous template was Ready and passed /health (verified "
                          "recoveries of rejected candidates). An old replica may keep serving meanwhile, so this is "
                          "not downtime.",
        },
        "downtime": {
            **describe([t["availability"]["downtime_seconds"] for t in measured]),
            "trials_with_availability_probe": len(measured),
        } if measured else "not measured (no trial polled Service availability)",
        "uncertainty": "Wilson 95% score intervals for the rates; durations are descriptive statistics of "
                       "individual trials, not confidence intervals.",
    }


def load(path):
    """(run metadata, trial rows, legacy report or None) from a run directory, trials.jsonl or legacy JSON."""
    path = Path(path)
    if path.is_dir():
        meta = json.loads((path / "run.json").read_text()) if (path / "run.json").exists() else {}
        path = path / "trials.jsonl"
    else:
        meta = {}
    if path.suffix == ".jsonl":
        rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        return meta, rows, None
    data = json.loads(path.read_text())
    return {"run_id": data.get("run_id"), "scope": data.get("scope")}, data["trials"], data


def report(path):
    meta, rows, legacy = load(path)
    if legacy is not None:
        return {**summarize(legacy), "evaluation": evaluate(rows)}
    return {"run_id": meta.get("run_id") or (rows[0].get("run_id") if rows else None), "run": meta,
            "evaluation": evaluate(rows)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("evidence", type=Path, help="run directory, trials.jsonl, or a 24 November JSON report")
    args = parser.parse_args()
    print(json.dumps(report(args.evidence), indent=2))
