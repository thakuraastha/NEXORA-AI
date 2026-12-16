"""Chaos engineering lab: inject controlled failures into the isolated chaos-shop app and measure how
effectively NEXORA detects, diagnoses, validates and (after approval) heals them.

Protocol per experiment (spec 12): define and record the healthy baseline (template, readiness and the
business answer), validate the isolated environment, inject one fault, measure detection, let NEXORA
collect evidence and diagnose, grade the diagnosis and the planned remediation, approve (--approve) and
measure recovery, verify the business answer after recovery, restore the baseline, verify the cleanup,
and write a JSON report (--report) with per-experiment results and mean / median / stdev / p90.

Safety: faults only ever touch the pod template of Deployment nexora-chaos/chaos-shop (restricted Pod Security, quota,
no-egress NetworkPolicy, CPU and memory limits). Nothing is injected without --confirm (the explicit
approval for a disruptive run). One experiment run at a time (file lock shared with failure_matrix.py).
SIGTERM, SIGHUP and Ctrl-C restore the baseline before exiting. Every wait is bounded.

Research baselines (--baseline): E is the complete NEXORA (default); D is AI + RAG without the later evidence
features; C is AI diagnosis without RAG; B is conventional automation (NEXORA self-healing disabled, only
Kubernetes itself recovers). The script sets the baseline through PUT /api/research/baseline before the first
experiment, records it in the report (and checks every healing run recorded the same one) and always restores E
afterwards, also on an error, SIGTERM, SIGHUP or Ctrl-C. Baseline A (manual DevOps recovery) needs a human
operator and is refused.

Run where kubectl reaches the cluster and NEXORA_API reaches the backend (on the VM: the backend
Service's cluster IP). NEXORA_TOKEN must be an operator token.
"""
import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import statistics
import subprocess
import sys
import time
import urllib.request

NAMESPACE, NAME = "nexora-chaos", "chaos-shop"
BUSINESS_PATH, BUSINESS_EXPECT = "quote/2", r'"total":\s*20\b'
HEALTH_PATH = "/health"  # the path chaos-shop serves for its probes (kubernetes/chaos/lab.yaml)
PROBES = ("readinessProbe", "livenessProbe", "startupProbe")
FAULT_ENV = ("MEMORY_MB", "PRICE", "DELAY_MS")  # variables only faults set; the baseline never carries them
TERMINAL = {"awaiting_approval", "validation_failed", "needs_human", "failed", "healed", "redeploy_failed", "rejected",
            "cleared", "superseded", "skipped_baseline"}
BASELINES = ("B", "C", "D", "E")
DEFAULT_BASELINE = "E"
RECOVERY_WINDOW = 600  # seconds baseline B waits for Kubernetes alone to restore a correct, healthy app
SETTLE_SECONDS = 30  # B: a fault that never shows is only called "no outage" after the rollout had time to start
LOCK = os.environ.get("NEXORA_CHAOS_LOCK", "/var/lock/nexora-chaos.lock")
RUN_DEADLINE = 900  # seconds a healing run may take to reach a terminal state


class Interrupted(SystemExit):
    """Raised from a signal handler so every `finally` (baseline restore) still runs."""


def on_signal(signum, _frame):
    raise Interrupted(128 + signum)


def kubectl(*args, stdin=None, timeout=60):
    return subprocess.run(["kubectl", "-n", NAMESPACE, *args], input=stdin, capture_output=True, text=True, check=True,
                          timeout=timeout).stdout


def deployment():
    return json.loads(kubectl("get", "deployment", NAME, "-o", "json"))


def set_template(template):
    kubectl("patch", "deployment", NAME, "--type", "json", "--patch-file", "/dev/stdin",
            stdin=json.dumps([{"op": "replace", "path": "/spec/template", "value": template}]))


def healthy(timeout=180):
    try:
        kubectl("rollout", "status", f"deployment/{NAME}", f"--timeout={timeout}s", timeout=timeout + 30)
        return True
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return False


def business_answer():
    """(correct, body) of the app's business request through the API server's Service proxy."""
    try:
        body = kubectl("get", "--raw", f"/api/v1/namespaces/{NAMESPACE}/services/{NAME}:http/proxy/{BUSINESS_PATH}")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        return False, type(exc).__name__
    return bool(re.search(BUSINESS_EXPECT, body)), body.strip()[:200]


# An approval redeploys, waits up to 180 s for the rollout and observes stability for 60 s.
APPROVE_TIMEOUT = 420


def api(method, path, body=None, timeout=60):
    request = urllib.request.Request(os.environ["NEXORA_API"].rstrip("/") + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + os.environ["NEXORA_TOKEN"],
                                              "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def with_env(template, **values):
    container = template["spec"]["containers"][0]
    env = [e for e in container.get("env", []) if e["name"] not in values]
    container["env"] = env + [{"name": k, "value": v} for k, v in values.items()]
    return template


def validate_environment():
    """The target must be the isolated lab: restricted Pod Security, a quota, no egress, limits set."""
    namespace = json.loads(subprocess.run(["kubectl", "get", "namespace", NAMESPACE, "-o", "json"], capture_output=True,
                                          text=True, check=True, timeout=60).stdout)
    problems = []
    if namespace["metadata"].get("labels", {}).get("pod-security.kubernetes.io/enforce") != "restricted":
        problems.append("namespace is not restricted")
    if not json.loads(kubectl("get", "resourcequota", "-o", "json"))["items"]:
        problems.append("no ResourceQuota")
    if "no-egress" not in kubectl("get", "networkpolicy", "-o", "name"):
        problems.append("no no-egress NetworkPolicy")
    limits = deployment()["spec"]["template"]["spec"]["containers"][0].get("resources", {}).get("limits", {})
    if not {"cpu", "memory"} <= set(limits):
        problems.append("container without CPU and memory limits")
    return problems


def probe_failure(template):
    """A rollout that moves the health probes to /healthz, a path chaos-shop does not serve (a common slip when a
    probe is copied from another chart). The business endpoint stays correct, but the kubelet gets HTTP 404:
    readiness keeps the new pod out of the Service (the old ReplicaSet keeps serving, unavailable replicas stay
    above 0) and liveness restarts it. A broken release, so the expected remediation is a rollback to the last
    verified revision."""
    container = template["spec"]["containers"][0]
    broken = [name for name in PROBES if "httpGet" in (container.get(name) or {})]
    if not broken:
        raise ValueError("chaos-shop declares no HTTP probe to break")
    for name in broken:
        container[name]["httpGet"]["path"] = "/healthz"
    return template


def config_drift(template):
    """An out-of-band edit of the live configuration, not a release: someone runs `kubectl set env` (or
    `kubectl edit`) on the Deployment and changes the unit PRICE from 10 to 12. Same image, pods Ready, HTTP 200,
    but /quote/2 answers 24 instead of 20.

    Why NEXORA heals it by rollback rather than by GitOps revert: Argo CD's application nexora-cluster-config
    (kubernetes/gitops/application.yaml) deliberately excludes the chaos lab (its image is substituted at deploy
    time), so NexoraConfigDrift cannot see this change and nothing reverts it to Git. What does see it is the
    business probe: NexoraLabAppIncorrect fires, a functional alert, and self-healing restores the pod template of
    the last verified revision (nexora.ai/verified-revision), the same path as wrong output. The edit is made to
    the Deployment rather than to the ConfigMap holding the code on purpose: a ConfigMap edit is not part of any
    pod template, so a template rollback could not undo it, and NEXORA may only read ConfigMaps here."""
    return with_env(template, PRICE="12")


def inject(kind, baseline):
    template = json.loads(json.dumps(baseline))
    if kind == "oom":
        with_env(template, CHAOS_MODE="oom", MEMORY_MB="180")
    elif kind == "crash-after-rollout":
        with_env(template, CHAOS_MODE="crash")
    elif kind == "bad-image":
        image = template["spec"]["containers"][0]["image"]
        template["spec"]["containers"][0]["image"] = image.split("@")[0] + "@sha256:" + "0" * 64
    elif kind == "bad-env":
        with_env(template, CHAOS_MODE="bad-env", PRICE="ten")
    elif kind == "cpu-throttle":
        with_env(template, CHAOS_MODE="cpu")
    elif kind == "slow-response":
        with_env(template, CHAOS_MODE="slow", DELAY_MS="12000")
    elif kind == "probe-failure":
        probe_failure(template)
    elif kind == "config-drift":
        config_drift(template)
    else:
        raise ValueError(kind)
    set_template(template)


# fault -> (expected remediation kind or None for a human, words a correct diagnosis names)
EXPECTED = {
    "oom": ("increase_memory", ("memory", "oom")),
    "crash-after-rollout": ("rollback", ("crash", "exit", "catalog", "keyerror", "start", "restart", "environment")),
    "bad-image": ("rollback", ("image", "pull")),
    "bad-env": ("rollback", ("environment", "variable", "price")),
    "cpu-throttle": ("increase_cpu", ("cpu", "throttl")),
    "slow-response": ("rollback", ("timed out", "time limit", "timeout", "slow", "latency")),
    "probe-failure": ("rollback", ("probe", "health", "readiness", "liveness", "404")),
    "config-drift": ("rollback", ("incorrect", "wrong", "unexpected", "price", "environment", "configuration")),
}


def baseline_of(template):
    """The healthy reference template: no fault mode, no fault-only variables and probes on the served health
    path, so a fault left behind by an interrupted earlier run never becomes the baseline."""
    template = with_env(json.loads(json.dumps(template)), CHAOS_MODE="none")
    container = template["spec"]["containers"][0]
    container["env"] = [e for e in container["env"] if e["name"] not in FAULT_ENV]
    for name in PROBES:
        if "httpGet" in (container.get(name) or {}):
            container[name]["httpGet"]["path"] = HEALTH_PATH
    return template


def stamp(value):
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).timestamp()


def measured(metrics):
    """How many Prometheus metrics in the evidence hold a value. The metrics line is always present, so its
    presence proves nothing: on 1 Dec every query had failed ("unavailable") while the report said True."""
    return sum(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (metrics or {}).values())


def find_run(started, detect_timeout):
    deadline = time.time() + detect_timeout
    while time.time() < deadline:
        runs = [r for r in api("GET", "/api/healing/runs") if r["namespace"] == NAMESPACE and r["deployment"] == NAME
                and r["detected_at"] and stamp(r["detected_at"]) >= started - 5]
        if runs:
            return runs[0]
        time.sleep(5)
    return None


def experiment(kind, baseline, approve, detect_timeout):
    started = time.time()
    inject(kind, baseline)
    result = {"fault": kind, "injected_at": datetime.fromtimestamp(started, timezone.utc).isoformat()}
    run = find_run(started, detect_timeout)
    if run is None:
        result.update(detected=False)
        return result
    result.update(detected=True, run_id=run["id"], alert=run.get("alert"), time_to_detect_s=round(time.time() - started))
    deadline = time.time() + RUN_DEADLINE
    while run["status"] not in TERMINAL and time.time() < deadline:
        time.sleep(5)
        run = api("GET", f"/api/healing/runs/{run['id']}")
    if run["status"] not in TERMINAL:
        result.update(status=run["status"], recovered=False, error=f"run not terminal after {RUN_DEADLINE} s")
        return result
    detail = api("GET", f"/api/healing/runs/{run['id']}")
    evidence = detail.get("evidence") or {}
    diagnosis = evidence.get("diagnosis") or {}
    result["research_baseline"] = evidence.get("research_baseline")
    kind_expected, keywords = EXPECTED[kind]
    text = (diagnosis.get("summary", "") + " " + " ".join(diagnosis.get("possible_causes", []))).lower()
    planned = (detail.get("plan") or {}).get("kind")
    result.update(status_after_validation=run["status"], time_to_validated_s=round(time.time() - started),
                  diagnosis=diagnosis.get("summary", "")[:200], diagnosis_engine=diagnosis.get("engine"),
                  diagnosis_confidence=diagnosis.get("confidence"),
                  # "measurement": the model's headline missed a measured cause and was replaced by it.
                  diagnosis_headline_source=diagnosis.get("headline_source"),
                  diagnosis_names_cause=any(k in text for k in keywords),
                  evidence_collected={"events": len(evidence.get("events") or []), "logs": len(evidence.get("logs") or []),
                                      "metrics_measured": measured(evidence.get("metrics")), "business_check": bool(evidence.get("business_check"))},
                  recalled_incidents=len(diagnosis.get("similar_incidents", [])),
                  remediation=planned, remediation_expected=kind_expected, remediation_correct=planned == kind_expected,
                  validation=(detail.get("validation") or {}).get("reason"))
    if approve and run["status"] == "awaiting_approval":
        healed = api("POST", f"/api/healing/runs/{run['id']}/approve", {"content_hash": run["content_hash"]},
                     timeout=APPROVE_TIMEOUT)
        correct, body = business_answer()
        checks = ((healed.get("validation") or {}).get("post_deploy_verification") or {}).get("checks")
        result.update(status=healed["status"], recovered=healed["status"] == "healed" and healthy(120) and correct,
                      business_answer_after_recovery=body, post_deploy_checks=checks,
                      time_to_recover_s=round(time.time() - started))
    else:
        result.update(status=run["status"], recovered=False)
    return result


def set_research_baseline(baseline):
    """Switch NEXORA's research configuration and confirm the backend reports exactly that one."""
    answer = api("PUT", "/api/research/baseline", {"baseline": baseline})
    if answer.get("baseline") != baseline:
        raise SystemExit(f"backend did not switch to research baseline {baseline}: {answer}")
    return answer


def restore_research_baseline():
    """Always leave the backend on the complete NEXORA (E); never mask the error that brought us here."""
    try:
        set_research_baseline(DEFAULT_BASELINE)
        return True
    except BaseException as exc:  # noqa: BLE001 - also a second signal during the restore
        print(json.dumps({"warning": "research baseline NOT restored to E; run PUT /api/research/baseline "
                                     '{"baseline": "E"} by hand', "error": f"{type(exc).__name__}: {exc}"[:300]}),
              file=sys.stderr, flush=True)
        return False


def kubernetes_only(kind, baseline, window):
    """Baseline B: inject, approve nothing, and wait up to `window` seconds for Kubernetes alone (restarts,
    rolling-update safety) to bring back a healthy rollout that answers the business request correctly.

    recovered: True once healthy and correct again after an observed outage; False when still broken at the end
    of the window; None when no outage was ever observed (Kubernetes' rolling update kept serving the old
    release, so there was nothing to recover from; fault_manifested says so)."""
    started = time.time()
    inject(kind, baseline)
    result = {"fault": kind, "injected_at": datetime.fromtimestamp(started, timezone.utc).isoformat(),
              "research_baseline": "B"}
    manifested, recovered, last = False, False, ""
    while time.time() - started < window:
        time.sleep(5)
        correct, last = business_answer()
        good = correct and healthy(5)
        manifested = manifested or not good
        if good and manifested:
            recovered = True
            break
        if good and time.time() - started >= SETTLE_SECONDS:
            recovered = None  # never broken: nothing to recover from
            break
    result.update(recovered=recovered, fault_manifested=manifested, recovery_window_s=window,
                  business_answer_at_end=last,
                  time_to_recover_s=round(time.time() - started) if recovered else None)
    # NEXORA still records the detection, but must not have acted on it.
    try:
        runs = [r for r in api("GET", "/api/healing/runs") if r["namespace"] == NAMESPACE and r["deployment"] == NAME
                and r["detected_at"] and stamp(r["detected_at"]) >= started - 5]
    except Exception as exc:
        runs, result["runs_error"] = [], f"{type(exc).__name__}: {exc}"[:200]
    result.update(detected=bool(runs), run_statuses=sorted({r["status"] for r in runs}),
                  nexora_acted=any(r["status"] != "skipped_baseline" for r in runs))
    if runs:
        result["time_to_detect_s"] = round(min(stamp(r["detected_at"]) for r in runs) - started)
    return result


def stats(values):
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    p90 = values[min(len(values) - 1, round(0.9 * (len(values) - 1)))]
    return {"n": len(values), "mean": round(statistics.mean(values), 1), "median": statistics.median(values),
            "stdev": round(statistics.stdev(values), 1) if len(values) > 1 else 0.0, "p90": p90,
            "min": values[0], "max": values[-1]}


def summarize(results, approve):
    """approve: recovery times are meaningful (the operator approved, or baseline B measured Kubernetes alone)."""
    detected = [r for r in results if r.get("detected")]
    return {
        "experiments": len(results),
        "detected": len(detected),
        "diagnosis_named_cause": sum(bool(r.get("diagnosis_names_cause")) for r in detected),
        "remediation_correct": sum(bool(r.get("remediation_correct")) for r in detected),
        "metrics_in_evidence": sum((r.get("evidence_collected") or {}).get("metrics_measured", 0) > 0 for r in detected),
        "validated_in_isolation": sum(r.get("status_after_validation") == "awaiting_approval" for r in detected),
        "recovered": sum(bool(r.get("recovered")) for r in results),
        # Baseline B only: the fault never broke the service (Kubernetes kept the old release serving).
        "no_outage_observed": sum(r.get("fault_manifested") is False for r in results),
        "cleanup_verified": sum(bool(r.get("cleanup_verified")) for r in results),
        "time_to_detect_s": stats([r.get("time_to_detect_s") for r in detected]),
        "time_to_recover_s": stats([r.get("time_to_recover_s") for r in results if r.get("recovered")]) if approve else None,
        "second_round_recalled_memory": sum(r.get("recalled_incidents", 0) > 0 for r in results if r["round"] > 1),
    }


def write_report(path, report):
    """Write this run's report. main() refused an existing path up front, so this only replaces the file this run
    owns; the replacement is atomic, so a reader never sees half a report."""
    if path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        temporary.write_text(json.dumps(report, indent=2))
        os.replace(temporary, path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--faults", default="oom,crash-after-rollout,bad-image")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--approve", action="store_true", help="act as the operator approving validated plans")
    parser.add_argument("--confirm", action="store_true", help="explicit approval to inject the faults")
    parser.add_argument("--detect-timeout", type=int, default=420)
    parser.add_argument("--baseline", default=DEFAULT_BASELINE, type=str.upper,
                        help="research configuration: E complete NEXORA, D AI+RAG, C AI without RAG, B Kubernetes only")
    parser.add_argument("--recovery-window", type=int, default=RECOVERY_WINDOW,
                        help="baseline B: seconds to wait for the app to recover on its own")
    parser.add_argument("--report", default=None, help="default: /var/lib/nexora/experiments/chaos-<baseline>-<time>.json")
    parser.add_argument("--force", action="store_true", help="replace an existing --report file")
    args = parser.parse_args(argv)
    if args.baseline == "A":
        raise SystemExit("baseline A (manual DevOps recovery) requires a human operator and cannot be automated; "
                         "run it by hand and time it, or choose --baseline B, C, D or E")
    if args.baseline not in BASELINES:
        raise SystemExit(f"unknown baseline {args.baseline!r}; choose one of {', '.join(BASELINES)}")
    if args.report is None:
        args.report = f"/var/lib/nexora/experiments/chaos-{args.baseline}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
    faults = args.faults.split(",")
    unknown = [f for f in faults if f not in EXPECTED]
    if unknown:
        raise SystemExit(f"unknown faults: {unknown}; known: {sorted(EXPECTED)}")
    if not args.confirm:
        print(json.dumps({"plan": {"namespace": NAMESPACE, "deployment": NAME, "faults": faults, "repeat": args.repeat,
                                   "baseline": args.baseline},
                          "injected": False, "reason": "dry run: pass --confirm to approve the injection"}))
        return 0
    if Path(args.report).exists() and not args.force:  # an earlier experiment's report is evidence
        raise SystemExit(f"{args.report} already exists; refusing to overwrite an earlier result. Choose another "
                         "--report path or pass --force to replace it deliberately.")
    lock = open(LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("another chaos experiment holds " + LOCK + "; refusing to overlap")
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, on_signal)
    problems = validate_environment()
    if problems:
        raise SystemExit("not the isolated lab: " + "; ".join(problems))
    try:
        research = set_research_baseline(args.baseline)
        return run_lab(args, faults, research)
    finally:
        restore_research_baseline()


def run_lab(args, faults, research):
    baseline = baseline_of(deployment()["spec"]["template"])
    set_template(baseline)
    correct, body = business_answer()
    if not healthy() or not correct:
        raise SystemExit(f"chaos-shop baseline is not healthy and correct ({body}); refusing to inject faults")
    report = {"environment": {"namespace": NAMESPACE, "deployment": NAME, "started_at": datetime.now(timezone.utc).isoformat(),
                              "research_baseline": args.baseline, "research_features": research.get("features"),
                              "baseline": {"business_answer": body, "image": baseline["spec"]["containers"][0]["image"],
                                           "resources": baseline["spec"]["containers"][0].get("resources")}},
              "configuration": {"faults": faults, "repeat": args.repeat, "approve": args.approve,
                                "detect_timeout_s": args.detect_timeout, "research_baseline": args.baseline,
                                "recovery_window_s": args.recovery_window if args.baseline == "B" else None},
              "results": []}
    try:
        for round_ in range(args.repeat):
            for kind in faults:
                outcome = {"fault": kind}
                try:
                    if args.baseline == "B":
                        outcome = kubernetes_only(kind, baseline, args.recovery_window)
                    else:
                        outcome = experiment(kind, baseline, args.approve, args.detect_timeout)
                        if outcome.get("research_baseline") not in (None, args.baseline):
                            outcome["error"] = (f"healing run used baseline {outcome['research_baseline']}, "
                                                f"not {args.baseline}: result is not comparable")
                except Interrupted:
                    outcome["error"] = "interrupted"
                    raise
                except Exception as exc:
                    outcome["error"] = f"{type(exc).__name__}: {exc}"[:300]
                finally:
                    set_template(baseline)  # always restore the baseline, healed or not
                    restored = healthy()
                    correct, body = business_answer()
                    outcome.update(round=round_ + 1, cleanup_verified=restored and correct, business_answer_after_cleanup=body)
                    report["results"].append(outcome)
                    print(json.dumps(outcome), flush=True)
    finally:
        report["summary"] = summarize(report["results"], args.approve or args.baseline == "B")
        report["environment"]["finished_at"] = datetime.now(timezone.utc).isoformat()
        write_report(args.report, report)
        print(json.dumps({"summary": report["summary"], "report": args.report}), flush=True)
    return 0 if report["summary"]["detected"] == len(report["results"]) else 1


if __name__ == "__main__":
    sys.exit(main())
