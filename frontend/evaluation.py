"""Evaluation figures computed at render time from recorded API data only.

Nothing here estimates, fills in or rounds up a number: shares are exact counts ("k of n") with a percentage
truncated to one decimal, medians are exact, and a value that was not recorded stays None ("not measured").
"""
import statistics
from collections import Counter
from datetime import datetime, timezone


def pct(part, whole):
    """Percentage truncated (never rounded up) to one decimal; None when there is nothing to divide by."""
    if not whole:
        return None
    tenths = part * 1000 // whole
    return f"{tenths // 10}%" if tenths % 10 == 0 else f"{tenths // 10}.{tenths % 10}%"


def share(part, whole):
    """'k of n (p%)', or 'k of 0' when nothing was recorded."""
    return f"{part} of {whole}" + (f" ({pct(part, whole)})" if whole else "")


def seconds(value):
    """An exact recorded duration; None stays 'not measured'."""
    if value is None:
        return "not measured"
    return f"{int(value)} s" if float(value).is_integer() else f"{value} s"


def median(values):
    return statistics.median(values) if values else None


def recorded(runs, key):
    return [r[key] for r in runs if r.get(key) is not None]


def experiments(data):
    """Every recorded run, tagged with its baseline and report file."""
    return [{**run, "baseline": report.get("baseline"), "report": report.get("report")}
            for report in (data or {}).get("reports") or [] for run in report.get("results") or []]


def group(runs, key):
    groups = {}
    for run in runs:
        groups.setdefault(run.get(key), []).append(run)
    return {k: groups[k] for k in sorted(groups, key=str)}


def tally(runs):
    """Counts and recorded timings for a set of runs."""
    diagnosed = [r for r in runs if r.get("diagnosis_confidence") is not None]
    return {
        "runs": len(runs),
        "detected": sum(r.get("detected") is True for r in runs),
        "recovered": sum(r.get("recovered") is True for r in runs),
        "remediation_recorded": sum(r.get("remediation") is not None for r in runs),
        "remediation_correct": sum(r.get("remediation_correct") is True for r in runs),
        "diagnosed": len(diagnosed),
        "named_cause": sum(r.get("diagnosis_names_cause") is True for r in runs),
        "confirmed": sum(r.get("diagnosis_confidence") == "confirmed" for r in runs),
        "sources": Counter(r.get("diagnosis_headline_source") or "not recorded" for r in diagnosed),
        "detect": recorded(runs, "time_to_detect_s"),
        "recover": recorded(runs, "time_to_recover_s"),
    }


def by_baseline(data):
    return {b: tally(runs) for b, runs in group(experiments(data), "baseline").items()}


def by_fault(data, baseline="E"):
    runs = [r for r in experiments(data) if r["baseline"] == baseline]
    return {f: tally(rs) for f, rs in group(runs, "fault").items()}


def findings(data):
    """Three to six plain sentences generated from the recorded runs; failures are stated, not hidden."""
    meaning = (data or {}).get("baselines") or {}
    groups = by_baseline(data)
    if not groups:
        return []
    out = []
    complete, kubernetes = groups.get("E"), groups.get("B")
    if complete and kubernetes:
        out.append(f"Without NEXORA self-healing (baseline B, {meaning.get('B', 'no description recorded')}) "
                   f"{kubernetes['recovered']} of {kubernetes['runs']} injected faults recovered within the experiment "
                   f"window and {kubernetes['detected']} of {kubernetes['runs']} were detected; complete NEXORA "
                   f"(baseline E) detected {complete['detected']} of {complete['runs']} and recovered "
                   f"{complete['recovered']} of {complete['runs']}.")
    text = "Recovery by configuration: " + "; ".join(
        f"{b} {share(t['recovered'], t['runs'])}" for b, t in groups.items()) + "."
    if "A" in meaning and "A" not in groups:
        text += " Baseline A (manual DevOps recovery) has no recorded runs, so it is not compared."
    out.append(text)
    if complete:
        faults = {f: median(t["recover"]) for f, t in by_fault(data, "E").items() if t["recover"]}
        text = (f"Complete NEXORA took a median {seconds(median(complete['detect']))} to detect "
                f"(n={len(complete['detect'])}) and {seconds(median(complete['recover']))} to recover "
                f"(n={len(complete['recover'])})")
        if len(faults) > 1:
            slow, fast = max(faults, key=faults.get), min(faults, key=faults.get)
            text += (f"; by fault type, median recovery ranged from {seconds(faults[fast])} ({fast}) "
                     f"to {seconds(faults[slow])} ({slow})")
        out.append(text + ".")
    timed = [(b, t) for b, t in groups.items() if t["recover"]]
    if len(timed) > 1:
        out.append("Median time to recover by configuration: " + "; ".join(
            f"{b} {seconds(median(t['recover']))} (n={len(t['recover'])})" for b, t in timed) + ".")
    if complete and complete["diagnosed"]:
        missed = [(f, t) for f, t in by_fault(data, "E").items() if t["named_cause"] < t["diagnosed"]]
        if missed:
            out.append("The diagnosis headline did not name the cause for " + "; ".join(
                f"{f} in {t['diagnosed'] - t['named_cause']} of {t['diagnosed']} complete-NEXORA runs"
                for f, t in missed) + f"; across all complete-NEXORA runs it named the cause in "
                f"{share(complete['named_cause'], complete['diagnosed'])}.")
        else:
            out.append(f"The diagnosis headline named the cause in all {complete['diagnosed']} complete-NEXORA runs.")
    total = sum(t["runs"] for t in groups.values())
    acted = sum(t["remediation_recorded"] for t in groups.values())
    correct = sum(t["remediation_correct"] for t in groups.values())
    text = (f"A remediation was recorded in {acted} of {total} experiments and graded correct in "
            f"{share(correct, acted)} of those")
    none = [b for b, t in groups.items() if not t["remediation_recorded"]]
    if none:
        text += f"; baseline {', '.join(none)} recorded no remediation"
    out.append(text + ".")
    return out[:6]


def moment(value):
    """An ISO timestamp from the API as an aware UTC datetime (naive values are stored as UTC); None if absent."""
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def heal_seconds(runs):
    """Detection-to-verified-heal durations of healed runs that recorded both timestamps in order."""
    out = []
    for run in runs:
        start, end = moment(run.get("detected_at")), moment(run.get("resolved_at"))
        if run.get("status") == "healed" and start and end and end >= start:
            out.append((end - start).total_seconds())
    return out
