"""Exercise intelligent progressive delivery (kubernetes/delivery) and approve promotions.

Canary (canary-shop): a good version must pass the 10/25/50 % steps, then wait at the approval gate until
it is promoted, then reach 100 %; a bad version (errors) must be aborted by the Prometheus analysis while
the stable version keeps serving. Blue-green (bluegreen-shop): a good version must pass its pre-promotion
analysis on the preview Service and wait for promotion before the active Service switches; a bad one must
be aborted with the active Service untouched. Every abort must raise NexoraRolloutAborted, which
Alertmanager sends to NEXORA as an incident.

  python3 scripts/progressive_delivery.py                       # canary then blue-green, about 13 minutes
  python3 scripts/progressive_delivery.py --mode canary         # canary only, about 8 minutes
  python3 scripts/progressive_delivery.py --promote canary-shop # human approval of a paused Rollout

Promotion is what `kubectl argo rollouts promote` does, without the plugin: unpause the spec and clear the
pause conditions through the status subresource. It never skips a running step, so approval cannot bypass
an analysis. Run where kubectl reaches the cluster (on the VM as root)."""
import argparse
import json
import math
import subprocess
import sys
import time

NAMESPACE, CANARY, BLUEGREEN = "nexora-delivery", "canary-shop", "bluegreen-shop"
ABORT_ALERT = "NexoraRolloutAborted"
# Prometheus alerts API through the API server's service proxy: no port-forward, no extra credentials.
PROMETHEUS_ALERTS = "/api/v1/namespaces/monitoring/services/nexora-monitoring-kube-pro-prometheus:9090/proxy/api/v1/alerts"


def kubectl(*args, stdin=None):
    return subprocess.run(["kubectl", "-n", NAMESPACE, *args], input=stdin, capture_output=True, text=True,
                          check=True, timeout=60).stdout


def pause(seconds):
    time.sleep(seconds)


def rollout(name=CANARY):
    return json.loads(kubectl("get", "rollout", name, "-o", "json"))


def release(version, fail_rate="0", delay_ms="0", name=CANARY):
    env = [{"name": "VERSION", "value": version}, {"name": "FAIL_RATE", "value": fail_rate},
           {"name": "DELAY_MS", "value": delay_ms}]
    kubectl("patch", "rollout", name, "--type", "json", "--patch-file", "/dev/stdin",
            stdin=json.dumps([{"op": "replace", "path": "/spec/template/spec/containers/0/env", "value": env}]))


def stable_version(item):
    stable = item["status"].get("stableRS")
    rs_list = json.loads(kubectl("get", "rs", "-l", "app=" + item["metadata"]["name"], "-o", "json"))["items"]
    for rs in rs_list:
        if rs["metadata"]["labels"].get("rollouts-pod-template-hash") == stable:
            return next(e["value"] for e in rs["spec"]["template"]["spec"]["containers"][0]["env"] if e["name"] == "VERSION")
    return None


# ----------------------------------------------------------------------------- canary steps and the gate


def canary_pods(weight, replicas):
    """Pods Argo Rollouts gives the canary without a traffic router: the only split it can achieve."""
    return math.ceil(weight * replicas / 100)


def declared_weight(steps, index):
    """The setWeight in effect at currentStepIndex (100 once every step has completed)."""
    if index is None or index >= len(steps):
        return 100
    weights = [s["setWeight"] for s in steps[:index + 1] if "setWeight" in s]
    return weights[-1] if weights else 0


def at_gate(item):
    """Waiting for a human: a canary at an indefinite `pause: {}` step, or a blue-green preview whose
    pre-promotion analysis has passed (autoPromotionEnabled: false)."""
    status, strategy = item.get("status", {}), item["spec"]["strategy"]
    if not status.get("pauseConditions"):
        return False
    if "blueGreen" in strategy:
        if not any(c.get("reason") == "BlueGreenPause" for c in status["pauseConditions"]):
            return False
        if strategy["blueGreen"].get("prePromotionAnalysis"):
            return status.get("blueGreen", {}).get("prePromotionAnalysisRunStatus", {}).get("status") == "Successful"
        return True
    steps, index = strategy["canary"].get("steps", []), status.get("currentStepIndex")
    return index is not None and index < len(steps) and "pause" in steps[index] and \
        not (steps[index]["pause"] or {}).get("duration")


def promote(name, item=None):
    """Approve a paused Rollout (plugin-free `kubectl argo rollouts promote`). Returns the patches applied."""
    item = item or rollout(name)
    patches = []
    if item["spec"].get("paused"):
        kubectl("patch", "rollout", name, "--type", "merge", "-p", json.dumps({"spec": {"paused": False}}))
        patches.append("spec.paused=false")
    if item.get("status", {}).get("pauseConditions"):
        kubectl("patch", "rollout", name, "--subresource=status", "--type", "merge",
                "-p", json.dumps({"status": {"pauseConditions": None}}))
        patches.append("status.pauseConditions=null")
    if not patches:
        raise RuntimeError(f"{name} is not paused; promote never skips a running step or analysis")
    return patches


def observe(item):
    status = item.get("status", {})
    observation = {"phase": status.get("phase"), "step": status.get("currentStepIndex"),
                   "new_pods": status.get("updatedReplicas", 0), "pods": status.get("replicas", 0)}
    if "canary" in item["spec"]["strategy"]:
        observation["declared_weight"] = declared_weight(item["spec"]["strategy"]["canary"].get("steps", []),
                                                         status.get("currentStepIndex"))
    return observation


def current(item):
    observed = item.get("status", {}).get("observedGeneration")
    return observed is None or str(observed) == str(item["metadata"].get("generation", observed))


def watch(name, timeout, stop_at_gate=False):
    """Follow a Rollout until it is Healthy (promoted), Aborted, or (stop_at_gate) waiting for approval."""
    started, seen = time.time(), []
    pause(5)
    while time.time() - started < timeout:
        item = rollout(name)
        status = item.get("status", {})
        if not current(item):  # the controller has not seen the latest change yet: its phase is stale
            pause(5)
            continue
        now = observe(item)
        if not seen or {k: v for k, v in seen[-1].items() if k != "phase"} != {k: v for k, v in now.items() if k != "phase"}:
            seen.append(now)
        result = {"seconds": round(time.time() - started), "steps_seen": seen, "item": item}
        if status.get("phase") == "Degraded" or status.get("abort"):
            return {"phase": "Aborted", "message": status.get("message", "")[:300], **result}
        if status.get("phase") == "Healthy" and status.get("currentPodHash") == status.get("stableRS"):
            return {"phase": "Healthy", **result}
        if stop_at_gate and at_gate(item):
            return {"phase": "Paused", **result}
        pause(5)
    return {"phase": "Timeout", "seconds": timeout, "steps_seen": seen, "item": rollout(name)}


def max_declared_weight(outcome):
    return max([s.get("declared_weight", 0) for s in outcome["steps_seen"]] or [0])


# ----------------------------------------------------------------------------- abort -> NEXORA incident


def abort_alert(name, timeout):
    """Wait for NexoraRolloutAborted about this Rollout to fire in Prometheus (Alertmanager then sends
    it to NEXORA's /api/alerts, keyed on namespace/rollout)."""
    started, state = time.time(), "not seen"
    while time.time() - started < timeout:
        alerts = json.loads(kubectl("get", "--raw", PROMETHEUS_ALERTS)).get("data", {}).get("alerts", [])
        for alert in alerts:
            labels = alert.get("labels", {})
            if labels.get("alertname") == ABORT_ALERT and labels.get("rollout") == name:
                state = alert.get("state", "unknown")
                if state == "firing":
                    return {"state": state, "seconds": round(time.time() - started), "labels": labels,
                            "nexora_correlation_key": f"{labels.get('namespace')}/{name}"}
        pause(10)
    return {"state": state, "seconds": timeout}


def analyses():
    runs = json.loads(kubectl("get", "analysisruns", "-o", "json"))["items"]
    runs.sort(key=lambda r: r["metadata"]["creationTimestamp"])
    return [{"name": r["metadata"]["name"], "phase": r.get("status", {}).get("phase"),
             "metrics": {m["name"]: [x.get("value") for x in m.get("measurements", [])][-3:]
                         for m in r.get("status", {}).get("metricResults", [])}} for r in runs[-2:]]


def summary(outcome):
    return {k: v for k, v in outcome.items() if k != "item"}


# ----------------------------------------------------------------------------- runs


def run_canary(args):
    item = rollout(CANARY)
    baseline, replicas = stable_version(item), item["spec"]["replicas"]
    good = f"v{int(time.time())}-good"
    release(good)
    gate = watch(CANARY, args.timeout, stop_at_gate=True)
    held = gate["phase"] == "Paused"
    if held:
        pause(args.gate_hold)  # an indefinite pause must still be waiting after the hold
        held = at_gate(rollout(CANARY)) and stable_version(rollout(CANARY)) == baseline
    print(json.dumps({"release": good, "stage": "approval gate", "held": held, **summary(gate)}), flush=True)
    approved = promote(CANARY) if held else []
    healthy = watch(CANARY, args.timeout) if approved else gate
    print(json.dumps({"release": good, "stage": "after approval", "patches": approved, **summary(healthy),
                      "stable_after": stable_version(healthy["item"]), "analyses": analyses()}), flush=True)
    bad = f"v{int(time.time())}-bad"
    release(bad, fail_rate="0.3")
    aborted = watch(CANARY, args.timeout)
    stable_after_abort = stable_version(aborted["item"])
    alert = abort_alert(CANARY, args.alert_wait) if aborted["phase"] == "Aborted" else {"state": "skipped"}
    print(json.dumps({"release": bad, "kind": "30% errors", **summary(aborted), "stable_after": stable_after_abort,
                      "abort_alert": alert, "analyses": analyses()}), flush=True)
    # Return the Rollout to the stable good version (what an operator does after an abort).
    release(good)
    watch(CANARY, args.timeout)
    return {
        "started_from": baseline,
        "achievable_split": {w: f"{canary_pods(w, replicas)}/{replicas} pods" for w in (10, 25, 50, 100)},
        "canary_held_at_approval_gate": held,
        "gate_weight": max_declared_weight(gate),
        "good_version_promoted": healthy["phase"] == "Healthy" and stable_version(healthy["item"]) == good,
        "bad_version_aborted": aborted["phase"] == "Aborted",
        "stable_kept_serving": stable_after_abort == good,
        "bad_version_max_weight": max_declared_weight(aborted),
        "abort_alert_fired": alert["state"] == "firing",
    }


def service_hashes():
    hashes = {}
    for role in ("active", "preview"):
        service = json.loads(kubectl("get", "service", f"{BLUEGREEN}-{role}", "-o", "json"))
        hashes[role] = service["spec"].get("selector", {}).get("rollouts-pod-template-hash")
    return hashes


def run_bluegreen(args):
    item = rollout(BLUEGREEN)
    baseline_hash, baseline = item["status"].get("stableRS"), stable_version(item)
    good = f"v{int(time.time())}-good"
    release(good, name=BLUEGREEN)
    gate = watch(BLUEGREEN, args.timeout, stop_at_gate=True)
    new_hash = gate["item"]["status"].get("currentPodHash")
    at_gate_services = service_hashes()
    held = gate["phase"] == "Paused" and at_gate_services == {"active": baseline_hash, "preview": new_hash}
    print(json.dumps({"release": good, "stage": "pre-promotion passed, awaiting approval", "held": held,
                      "services": at_gate_services, **summary(gate)}), flush=True)
    approved = promote(BLUEGREEN) if held else []
    healthy = watch(BLUEGREEN, args.timeout) if approved else gate
    after = service_hashes()
    print(json.dumps({"release": good, "stage": "after approval", "patches": approved, "services": after,
                      **summary(healthy), "analyses": analyses()}), flush=True)
    bad = f"v{int(time.time())}-bad"
    release(bad, fail_rate="0.3", name=BLUEGREEN)
    aborted = watch(BLUEGREEN, args.timeout)
    after_abort = service_hashes()
    alert = abort_alert(BLUEGREEN, args.alert_wait) if aborted["phase"] == "Aborted" else {"state": "skipped"}
    print(json.dumps({"release": bad, "kind": "30% errors", **summary(aborted), "services": after_abort,
                      "abort_alert": alert, "analyses": analyses()}), flush=True)
    release(good, name=BLUEGREEN)
    watch(BLUEGREEN, args.timeout)
    return {
        "started_from": baseline,
        "preview_held_until_approved": held,
        "active_switched_on_approval": healthy["phase"] == "Healthy" and after["active"] == new_hash,
        "bad_version_aborted": aborted["phase"] == "Aborted",
        "active_untouched_by_bad_version": after_abort["active"] == new_hash,
        "abort_alert_fired": alert["state"] == "firing",
    }


def passed(verdict):
    return all(v for k, v in verdict.items() if isinstance(v, bool))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=["canary", "bluegreen", "all"], default="all")
    parser.add_argument("--promote", choices=[CANARY, BLUEGREEN],
                        help="approve: promote this paused Rollout and exit (the human approval step)")
    parser.add_argument("--timeout", type=int, default=600, help="seconds to wait for each rollout stage")
    parser.add_argument("--gate-hold", type=int, default=20, help="seconds the approval gate must keep waiting")
    parser.add_argument("--alert-wait", type=int, default=120, help="seconds to wait for the abort alert to fire")
    args = parser.parse_args(argv)
    if args.promote:
        item = rollout(args.promote)
        try:
            patches = promote(args.promote, item)
        except RuntimeError as exc:
            print(json.dumps({"rollout": args.promote, "promoted": False, "reason": str(exc)}), flush=True)
            return 2
        print(json.dumps({"rollout": args.promote, "promoted": True, "was_at_approval_gate": at_gate(item),
                          "patches": patches}), flush=True)
        return 0
    verdict = {}
    if args.mode in ("canary", "all"):
        verdict["canary"] = run_canary(args)
    if args.mode in ("bluegreen", "all"):
        verdict["bluegreen"] = run_bluegreen(args)
    print(json.dumps({"verdict": verdict}), flush=True)
    return 0 if all(passed(v) for v in verdict.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
