"""Summarize one generation-benchmark run (docs/research/generation-benchmark/<timestamp>/attempts.jsonl).

Rates use the full denominator: every recorded attempt of the group, including failures, rejections, timeouts and
platform errors. Each rate carries a 95% Wilson score interval. Success is recomputed here from the recorded stages,
not taken from the runner's outcome field: a web (fastapi-web) attempt counts only if its browser stage passed, so an
API-only pass of a web spec is never a full-stack success (it is reported separately as api_only_pass).

Writes summary-<UTC timestamp>.json next to attempts.jsonl (never overwriting) and prints a Markdown table.
"""

import argparse
import json
import math
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

STAGES = ["scope", "generation", "static", "approval", "runtime", "browser"]
Z95 = 1.959963984540054


def wilson(successes, total, z=Z95):
    """95% Wilson score interval for a binomial proportion; None when there are no attempts."""
    if total == 0:
        return None
    p = successes / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return [round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)]


def rate(successes, total):
    return {
        "count": successes,
        "of": total,
        "rate": round(successes / total, 4) if total else None,
        "wilson_95": wilson(successes, total),
    }


def required(profile):
    return STAGES if profile == "fastapi-web" else STAGES[:-1]


def succeeded(attempt):
    """Every required stage passed (browser included for web specs) within the spec's repair budget."""
    stages = attempt.get("stages", {})
    passed = all(stages.get(name, {}).get("status") == "passed" for name in required(attempt.get("profile")))
    repairs, budget = attempt.get("repair_attempts"), attempt.get("repair_budget")
    return passed and isinstance(repairs, int) and isinstance(budget, int) and repairs <= budget


def api_only(attempt):
    stages = attempt.get("stages", {})
    return (
        attempt.get("profile") == "fastapi-web"
        and stages.get("runtime", {}).get("status") == "passed"
        and stages.get("browser", {}).get("status") != "passed"
    )


def latency(values):
    values = sorted(value for value in values if isinstance(value, (int, float)))
    if not values:
        return None
    p90 = values[min(len(values) - 1, math.ceil(0.9 * len(values)) - 1)]
    return {"n": len(values), "median": round(statistics.median(values), 3), "p90": round(p90, 3), "max": round(values[-1], 3)}


def group(attempts):
    total = len(attempts)
    successes = [a for a in attempts if succeeded(a)]
    stage_counts = {}
    for name in STAGES:
        relevant = [a for a in attempts if name in required(a.get("profile"))]
        if relevant:
            reached = [a for a in relevant if a.get("stages", {}).get(name, {}).get("status") not in {None, "not_run"}]
            passed = [a for a in reached if a["stages"][name]["status"] == "passed"]
            stage_counts[name] = {
                "attempts": len(relevant),
                "reached": len(reached),
                "passed": len(passed),
                "pass_rate_of_all_attempts": rate(len(passed), len(relevant)),
                "latency_seconds": latency(a["stages"][name].get("latency_seconds") for a in reached),
            }
    return {
        "attempts": total,
        "success": rate(len(successes), total),
        "first_attempt_success": rate(sum(1 for a in successes if a.get("repair_attempts") == 0), total),
        "success_after_repair": rate(sum(1 for a in successes if (a.get("repair_attempts") or 0) > 0), total),
        "timeout": rate(sum(1 for a in attempts if any(s.get("status") == "timeout" for s in a.get("stages", {}).values())), total),
        "rejected": rate(sum(1 for a in attempts if a.get("stages", {}).get("approval", {}).get("status") == "rejected"), total),
        "platform_error": rate(sum(1 for a in attempts if any(s.get("status") == "error" for s in a.get("stages", {}).values())), total),
        "api_only_pass_not_counted": sum(1 for a in attempts if api_only(a)),
        "repair_attempts": latency(a.get("repair_attempts") for a in attempts),
        "stages": stage_counts,
        "model_calls": "not exposed by the NEXORA API" if all(a.get("model_calls") is None for a in attempts) else "see attempts",
        "tokens": "not exposed by the NEXORA API" if all(a.get("tokens") is None for a in attempts) else "see attempts",
    }


def summarize(attempts):
    by_profile = {}
    for attempt in attempts:
        by_profile.setdefault(attempt.get("profile"), []).append(attempt)
    by_spec = {}
    for attempt in attempts:
        by_spec.setdefault(attempt.get("spec_id"), []).append(attempt)
    web = by_profile.get("fastapi-web", [])
    api_profiles = [a for a in attempts if a.get("profile") != "fastapi-web"]
    return {
        "overall": group(attempts),
        "full_stack_web": group(web),
        "api_only_profiles": group(api_profiles),
        "by_profile": {name: group(items) for name, items in sorted(by_profile.items())},
        "by_spec": {
            name: {"attempts": len(items), "successes": sum(map(succeeded, items)),
                   "outcomes": sorted(a.get("outcome") or "unrecorded" for a in items)}
            for name, items in sorted(by_spec.items())
        },
        "acceptance_bundles_matching_repository": sum(
            1 for a in attempts if (a.get("validation") or {}).get("acceptance_bundle_matches_repository")
        ),
    }


def percent(item):
    if not item["of"]:
        return "n/a"
    low, high = item["wilson_95"]
    return f"{item['count']}/{item['of']} = {100 * item['rate']:.1f}% (95% CI {100 * low:.1f}-{100 * high:.1f}%)"


def markdown(summary):
    rows = [("All attempts", summary["overall"]), ("Full-stack web (browser stage required)", summary["full_stack_web"]),
            ("API-only profiles", summary["api_only_profiles"])]
    rows += [(f"Profile {name}", data) for name, data in summary["by_profile"].items()]
    lines = ["| Group | Success | First attempt | After repair | Timeouts | Rejected |", "|---|---|---|---|---|---|"]
    for label, data in rows:
        lines.append(f"| {label} | {percent(data['success'])} | {percent(data['first_attempt_success'])} | "
                     f"{percent(data['success_after_repair'])} | {percent(data['timeout'])} | {percent(data['rejected'])} |")
    lines.append("")
    lines.append(f"Web attempts that passed the API but not the browser stage (not counted as success): "
                 f"{summary['full_stack_web']['api_only_pass_not_counted']}")
    return "\n".join(lines)


def load(folder):
    path = Path(folder) / "attempts.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("run_directory")
    args = parser.parse_args(argv)
    folder = Path(args.run_directory)
    attempts = load(folder)
    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "run_directory": folder.name,
        "denominator": "every recorded attempt, including failures, rejections, timeouts and platform errors",
        **summarize(attempts),
    }
    target = folder / ("summary-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + ".json")
    with target.open("x") as handle:
        handle.write(json.dumps(summary, indent=2) + "\n")
    print(markdown(summary))
    print(f"\nWritten: {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
