"""Exercise intelligent progressive delivery: a good version must be promoted step by step, and a bad
version (errors or latency) must be aborted by the Prometheus analysis while the stable version keeps
serving every request. Run where kubectl reaches the cluster (on the VM as root)."""
import argparse
import json
import subprocess
import sys
import time

NAMESPACE, NAME = "nexora-delivery", "canary-shop"


def kubectl(*args, stdin=None):
    return subprocess.run(["kubectl", "-n", NAMESPACE, *args], input=stdin, capture_output=True, text=True,
                          check=True, timeout=60).stdout


def rollout():
    return json.loads(kubectl("get", "rollout", NAME, "-o", "json"))


def release(version, fail_rate="0", delay_ms="0"):
    env = [{"name": "VERSION", "value": version}, {"name": "FAIL_RATE", "value": fail_rate},
           {"name": "DELAY_MS", "value": delay_ms}]
    kubectl("patch", "rollout", NAME, "--type", "json", "--patch-file", "/dev/stdin",
            stdin=json.dumps([{"op": "replace", "path": "/spec/template/spec/containers/0/env", "value": env}]))


def stable_version(item):
    stable = item["status"].get("stableRS")
    for rs in json.loads(kubectl("get", "rs", "-l", "app=" + NAME, "-o", "json"))["items"]:
        if rs["metadata"]["labels"].get("rollouts-pod-template-hash") == stable:
            return next(e["value"] for e in rs["spec"]["template"]["spec"]["containers"][0]["env"] if e["name"] == "VERSION")
    return None


def watch(expect, timeout):
    """Follow the rollout until it is Healthy (promoted) or Degraded (aborted)."""
    started, weights = time.time(), []
    time.sleep(5)
    while time.time() - started < timeout:
        item = rollout()
        phase = item["status"].get("phase")
        weight = item["status"].get("canary", {}).get("weights", {}).get("canary", {}).get("weight")
        if weight is not None and (not weights or weights[-1] != weight):
            weights.append(weight)
        if phase == "Healthy" and item["status"].get("currentPodHash") == item["status"].get("stableRS"):
            return {"phase": phase, "seconds": round(time.time() - started), "weights_seen": weights, "item": item}
        if phase == "Degraded" or item["status"].get("abort"):
            return {"phase": "Aborted", "seconds": round(time.time() - started), "weights_seen": weights, "item": item,
                    "message": item["status"].get("message", "")[:300]}
        time.sleep(5)
    return {"phase": "Timeout", "seconds": timeout, "weights_seen": weights, "item": rollout()}


def analyses():
    runs = json.loads(kubectl("get", "analysisruns", "-o", "json"))["items"]
    runs.sort(key=lambda r: r["metadata"]["creationTimestamp"])
    return [{"name": r["metadata"]["name"], "phase": r.get("status", {}).get("phase"),
             "metrics": {m["name"]: [x.get("value") for x in m.get("measurements", [])][-3:]
                         for m in r.get("status", {}).get("metricResults", [])}} for r in runs[-2:]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    results = []
    baseline = stable_version(rollout())
    good = f"v{int(time.time())}-good"
    release(good)
    outcome = watch("Healthy", args.timeout)
    results.append({"release": good, "kind": "healthy", "outcome": outcome["phase"], "seconds": outcome["seconds"],
                    "canary_weights": outcome["weights_seen"], "stable_after": stable_version(outcome["item"]),
                    "analyses": analyses()})
    print(json.dumps(results[-1]), flush=True)
    bad = f"v{int(time.time())}-bad"
    release(bad, fail_rate="0.3")
    outcome = watch("Aborted", args.timeout)
    results.append({"release": bad, "kind": "30% errors", "outcome": outcome["phase"], "seconds": outcome["seconds"],
                    "canary_weights": outcome["weights_seen"], "stable_after": stable_version(outcome["item"]),
                    "message": outcome.get("message", ""), "analyses": analyses()})
    print(json.dumps(results[-1]), flush=True)
    # Return the Rollout to the stable good version (what an operator does after an abort).
    release(good)
    watch("Healthy", args.timeout)
    verdict = {
        "started_from": baseline,
        "good_version_promoted": results[0]["outcome"] == "Healthy" and results[0]["stable_after"] == good,
        "bad_version_aborted": results[1]["outcome"] == "Aborted",
        "stable_kept_serving": results[1]["stable_after"] == good,
        "bad_version_max_weight": max(results[1]["canary_weights"] or [0]),
    }
    print(json.dumps({"verdict": verdict}), flush=True)
    return 0 if verdict["good_version_promoted"] and verdict["bad_version_aborted"] and verdict["stable_kept_serving"] else 1


if __name__ == "__main__":
    sys.exit(main())
