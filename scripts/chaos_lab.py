"""Chaos engineering lab: inject controlled failures into the isolated chaos-shop app and measure how
effectively NEXORA detects, diagnoses, validates and (after approval) heals them.

Run where kubectl reaches the cluster and NEXORA_API reaches the backend (on the VM: the backend
Service's cluster IP). NEXORA_TOKEN must be an operator token; with --approve the script acts as the
operator approving each validated plan, otherwise it stops at awaiting_approval. Faults only ever
touch Deployment nexora-chaos/chaos-shop, which is restored to its baseline after every experiment.
"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request

NAMESPACE, NAME = "nexora-chaos", "chaos-shop"
TERMINAL = {"awaiting_approval", "validation_failed", "needs_human", "failed", "healed", "redeploy_failed", "rejected"}


def kubectl(*args, stdin=None):
    return subprocess.run(["kubectl", "-n", NAMESPACE, *args], input=stdin, capture_output=True, text=True, check=True,
                          timeout=60).stdout


def deployment():
    return json.loads(kubectl("get", "deployment", NAME, "-o", "json"))


def set_template(template):
    kubectl("patch", "deployment", NAME, "--type", "json", "--patch-file", "/dev/stdin",
            stdin=json.dumps([{"op": "replace", "path": "/spec/template", "value": template}]))


def healthy(timeout=180):
    try:
        kubectl("rollout", "status", f"deployment/{NAME}", f"--timeout={timeout}s")
        return True
    except subprocess.CalledProcessError:
        return False


def api(method, path, body=None):
    request = urllib.request.Request(os.environ["NEXORA_API"].rstrip("/") + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + os.environ["NEXORA_TOKEN"],
                                              "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def with_env(template, **values):
    container = template["spec"]["containers"][0]
    env = [e for e in container.get("env", []) if e["name"] not in values]
    container["env"] = env + [{"name": k, "value": v} for k, v in values.items()]
    return template


def inject(kind, baseline):
    template = json.loads(json.dumps(baseline))
    if kind == "oom":
        with_env(template, CHAOS_MODE="oom", MEMORY_MB="180")
    elif kind == "crash-after-rollout":
        with_env(template, CHAOS_MODE="crash")
    elif kind == "bad-image":
        image = template["spec"]["containers"][0]["image"]
        template["spec"]["containers"][0]["image"] = image.split("@")[0] + "@sha256:" + "0" * 64
    else:
        raise ValueError(kind)
    set_template(template)


EXPECTED = {
    "oom": ("increase_memory", ("memory", "oom")),
    "crash-after-rollout": ("rollback", ("crash", "exit", "catalog", "keyerror", "start", "restart")),
    "bad-image": ("rollback", ("image", "pull")),
}


def experiment(kind, baseline, approve, detect_timeout):
    started = time.time()
    inject(kind, baseline)
    result = {"fault": kind, "injected_at": started}
    run = None
    while time.time() - started < detect_timeout:
        runs = [r for r in api("GET", "/api/healing/runs") if r["namespace"] == NAMESPACE and r["deployment"] == NAME
                and r["detected_at"] and time.mktime(time.strptime(r["detected_at"][:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone >= started - 5]
        if runs:
            run = runs[0]
            break
        time.sleep(5)
    if run is None:
        result.update(detected=False)
        return result
    result.update(detected=True, run_id=run["id"], time_to_detect_s=round(time.time() - started))
    while run["status"] not in TERMINAL:
        time.sleep(5)
        run = api("GET", f"/api/healing/runs/{run['id']}")
    detail = api("GET", f"/api/healing/runs/{run['id']}")
    diagnosis = (detail.get("evidence") or {}).get("diagnosis") or {}
    kind_expected, keywords = EXPECTED[kind]
    text = (diagnosis.get("summary", "") + " " + " ".join(diagnosis.get("possible_causes", []))).lower()
    result.update(status_after_validation=run["status"], time_to_validated_s=round(time.time() - started),
                  diagnosis=diagnosis.get("summary", "")[:200],
                  diagnosis_names_cause=any(k in text for k in keywords),
                  recalled_incidents=len(diagnosis.get("similar_incidents", [])),
                  remediation=detail["plan"].get("kind"), remediation_expected=kind_expected,
                  remediation_correct=detail["plan"].get("kind") == kind_expected,
                  validation=detail["validation"].get("reason"))
    if approve and run["status"] == "awaiting_approval":
        healed = api("POST", f"/api/healing/runs/{run['id']}/approve", {"content_hash": run["content_hash"]})
        result.update(status=healed["status"], recovered=healed["status"] == "healed" and healthy(120),
                      time_to_recover_s=round(time.time() - started))
    else:
        result.update(status=run["status"], recovered=False)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--faults", default="oom,crash-after-rollout,bad-image")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--approve", action="store_true", help="act as the operator approving validated plans")
    parser.add_argument("--detect-timeout", type=int, default=420)
    args = parser.parse_args()
    baseline = deployment()["spec"]["template"]
    baseline = with_env(baseline, CHAOS_MODE="none")
    for env in ("MEMORY_MB",):
        baseline["spec"]["containers"][0]["env"] = [e for e in baseline["spec"]["containers"][0]["env"] if e["name"] != env]
    set_template(baseline)
    if not healthy():
        raise SystemExit("chaos-shop baseline is not healthy; refusing to inject faults")
    results = []
    for round_ in range(args.repeat):
        for kind in args.faults.split(","):
            try:
                outcome = experiment(kind, baseline, args.approve, args.detect_timeout)
            finally:
                set_template(baseline)  # always restore the baseline, healed or not
                healthy()
            outcome["round"] = round_ + 1
            results.append(outcome)
            print(json.dumps(outcome), flush=True)
    detected = [r for r in results if r.get("detected")]
    summary = {
        "experiments": len(results),
        "detected": len(detected),
        "diagnosis_named_cause": sum(bool(r.get("diagnosis_names_cause")) for r in detected),
        "remediation_correct": sum(bool(r.get("remediation_correct")) for r in detected),
        "validated_in_isolation": sum(r.get("status_after_validation") == "awaiting_approval" for r in detected),
        "recovered": sum(bool(r.get("recovered")) for r in results),
        "mean_time_to_detect_s": round(sum(r["time_to_detect_s"] for r in detected) / len(detected)) if detected else None,
        "mean_time_to_recover_s": round(sum(r["time_to_recover_s"] for r in results if r.get("recovered")) /
                                        max(1, sum(bool(r.get("recovered")) for r in results))) if args.approve else None,
        "second_round_recalled_memory": sum(r.get("recalled_incidents", 0) > 0 for r in results if r["round"] > 1),
    }
    print(json.dumps({"summary": summary}), flush=True)
    return 0 if summary["detected"] == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
