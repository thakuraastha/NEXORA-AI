"""Summarize observed controller trials without manufacturing unmeasured baselines."""

import argparse
import json
import statistics
from pathlib import Path


def summarize(data):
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(json.loads(args.evidence.read_text())), indent=2))
