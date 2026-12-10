"""Feature 8 controlled failure injection. Each scenario injects one fault into an isolated target (the
chaos-lab namespace) or, for platform dependencies, a short and reversible fault, then measures what
NEXORA detected, how fast, what it concluded, whether recovery was verified - and always restores.

Run on the VM as root (kubectl reaches the cluster; NEXORA_API is the backend Service; NEXORA_TOKEN is an
operator token and NEXORA_WEBHOOK_TOKEN the Alertmanager credential). --approve acts as the operator
approving validated self-healing plans. Prints one JSON line per scenario and a summary.
"""
import argparse
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request

CHAOS, SHOP = "nexora-chaos", "chaos-shop"
LOCK = os.environ.get("NEXORA_CHAOS_LOCK", "/var/lock/nexora-chaos.lock")  # shared with chaos_lab.py


class Interrupted(SystemExit):
    """Raised from SIGTERM/SIGHUP so every scenario's `finally` (restore and cleanup) still runs."""


def on_signal(signum, _frame):
    raise Interrupted(128 + signum)


def kubectl(*args, stdin=None, check=True, timeout=90):
    return subprocess.run(["kubectl", *args], input=stdin, capture_output=True, text=True, check=check,
                          timeout=timeout).stdout


def api(method, path, body=None, token=None, timeout=120):
    request = urllib.request.Request(os.environ["NEXORA_API"].rstrip("/") + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + (token or os.environ["NEXORA_TOKEN"]),
                                              "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        return {"_status": exc.code, **json.loads(exc.read() or b"{}")}


def wait(predicate, timeout, every=5):
    started = time.time()
    while time.time() - started < timeout:
        value = predicate()
        if value:
            return value, round(time.time() - started)
        time.sleep(every)
    return None, round(time.time() - started)


def open_event(kind):
    for group in api("GET", "/api/operations/overview").get("incidents", []):
        for item in group["signals"]:
            if item["kind"] == kind:
                return {**item, "correlation_key": group["correlation_key"], "incident_id": group["incident_id"]}
    return None


def shop_template():
    return json.loads(kubectl("-n", CHAOS, "get", "deployment", SHOP, "-o", "json"))["spec"]["template"]


def set_shop(template, wait=True):
    """Apply a pod template. A faulty version never becomes ready, so only the baseline is waited for."""
    kubectl("-n", CHAOS, "patch", "deployment", SHOP, "--type", "json", "--patch-file", "/dev/stdin",
            stdin=json.dumps([{"op": "replace", "path": "/spec/template", "value": template}]))
    if wait:
        kubectl("-n", CHAOS, "rollout", "status", f"deployment/{SHOP}", "--timeout=240s", check=False, timeout=260)


def with_mode(template, mode):
    template = json.loads(json.dumps(template))
    container = template["spec"]["containers"][0]
    container["env"] = [e for e in container.get("env", []) if e["name"] not in {"CHAOS_MODE", "MEMORY_MB"}] + \
        [{"name": "CHAOS_MODE", "value": mode}]
    return template


# ----------------------------------------------------------------------------- scenarios


def ollama_unavailable(args):
    """AI diagnosis unavailable / inference timeouts: a NetworkPolicy drops traffic to Ollama."""
    policy = {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
              "metadata": {"name": "failure-matrix-block-ollama", "namespace": "nexora"},
              "spec": {"podSelector": {"matchLabels": {"app": "ollama"}}, "policyTypes": ["Ingress"], "ingress": []}}
    started = time.time()
    kubectl("apply", "-f", "-", stdin=json.dumps(policy))
    try:
        event, detect = wait(lambda: open_event("ollama_unavailable"), 300)
        circuit, opened = wait(_circuit_open, 360, 10)
        t = time.time()
        diagnosis = api("POST", "/api/diagnose", {"log": "Last State: Terminated\nReason: OOMKilled\nExit Code: 137"})
        latency = round(time.time() - t, 1)
    finally:
        kubectl("delete", "networkpolicy", "-n", "nexora", "failure-matrix-block-ollama", "--ignore-not-found")
    cleared, clear_s = wait(lambda: open_event("ollama_unavailable") is None, 400, 10)
    return {"detected": bool(event), "time_to_detect_s": detect, "circuit_opened": bool(circuit), "time_to_circuit_open_s": opened,
            "diagnosis_engine": diagnosis.get("engine"), "diagnosis_confidence": diagnosis.get("confidence"),
            "diagnosis_correct": "memory" in diagnosis.get("summary", "").lower(), "diagnosis_latency_s": latency,
            "recovered": bool(cleared), "time_to_clear_s": clear_s, "total_s": round(time.time() - started)}


def _circuit_open():
    metrics = urllib.request.urlopen(os.environ["NEXORA_API"].rstrip("/") + "/metrics", timeout=10).read().decode()
    return 'nexora_circuit_open{circuit="ollama"} 1.0' in metrics


def stalled_generation(args):
    """A generation job that stopped heart-beating must be recovered. An idle worker interrupts it first (in about
    1 s, live 1 Dec); the watchdog cancels it only when the worker thread itself is gone. Report which one did."""
    job_id = "f" * 28 + str(int(time.time()))[-4:]
    old = (datetime.now(timezone.utc) - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S.%f")
    insert = ("import sqlite3; c=sqlite3.connect('/app/data/nexora.db', timeout=30); "
              f"c.execute(\"insert into generation_jobs (id, status, message, request_json, created_at, updated_at) values "
              f"('{job_id}', 'running', 'injected by failure matrix', '{{}}', '{old}', '{old}')\"); c.commit()")
    pod = kubectl("-n", "nexora", "get", "pod", "-l", "app=nexora-backend", "-o", "jsonpath={.items[0].metadata.name}")
    started = time.time()
    kubectl("-n", "nexora", "exec", pod, "--", "python", "-c", insert)
    status = ("import sqlite3; print(sqlite3.connect('/app/data/nexora.db', timeout=30).execute("
              f"\"select status from generation_jobs where id='{job_id}'\").fetchone()[0])")
    final, took = wait(lambda: (lambda s: s if s != "running" else None)(
        kubectl("-n", "nexora", "exec", pod, "--", "python", "-c", status).strip()), 180)
    recovered_by = {"cancelled": "watchdog", "interrupted": "worker sweep"}.get(final)
    return {"detected": bool(recovered_by), "recovered": bool(recovered_by), "recovered_by": recovered_by,
            "final_status": final, "recovery_level": 1, "time_to_recover_s": took, "total_s": round(time.time() - started)}


def chaos_mode(mode, expected_kind, args):
    """HTTP 503 or wrong output despite HTTP 200: Blackbox probes -> alert -> self-healing -> verified."""
    baseline = shop_template()
    started = time.time()
    set_shop(with_mode(baseline, mode), wait=False)
    try:
        run, detect = wait(lambda: next((r for r in api("GET", "/api/healing/runs") if r["deployment"] == SHOP
                                         and r["detected_at"] and r["detected_at"][:19] >= datetime.fromtimestamp(started - 5, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")), None), 600, 10)
        if not run:
            return {"detected": False, "total_s": round(time.time() - started)}
        run, _ = wait(lambda: (lambda r: r if r["status"] not in {"detected", "diagnosing", "validating"} else None)(
            api("GET", f"/api/healing/runs/{run['id']}")), 600, 5)
        result = {"detected": True, "time_to_detect_s": detect, "alert": run["alert"], "status_after_validation": run["status"],
                  "remediation": run["plan"].get("kind"), "remediation_correct": run["plan"].get("kind") == expected_kind,
                  "diagnosis": ((run.get("evidence") or {}).get("diagnosis") or {}).get("summary", "")[:160],
                  "confidence": ((run.get("evidence") or {}).get("diagnosis") or {}).get("confidence")}
        if args.approve and run["status"] == "awaiting_approval":
            healed = api("POST", f"/api/healing/runs/{run['id']}/approve", {"content_hash": run["content_hash"]}, timeout=400)
            verification = (healed.get("validation") or {}).get("post_deploy_verification", {})
            result.update(status=healed["status"], recovered=healed["status"] == "healed",
                          functional_checks=verification.get("checks"), time_to_recover_s=round(time.time() - started))
        return result
    finally:
        set_shop(baseline)


def duplicate_alerts(args):
    """The same alert delivered twice: one event, counted twice - never two incidents."""
    fingerprint = f"matrix{int(time.time())}"
    payload = {"alerts": [{"status": "firing", "fingerprint": fingerprint, "startsAt": datetime.now(timezone.utc).isoformat(),
                           "labels": {"alertname": "FailureMatrixDuplicate", "severity": "warning", "namespace": "nexora-chaos",
                                      "deployment": "matrix-probe"}, "annotations": {"summary": "duplicate delivery test"}}]}
    token = os.environ["NEXORA_WEBHOOK_TOKEN"]
    first = api("POST", "/api/alerts", payload, token=token)
    second = api("POST", "/api/alerts", payload, token=token)
    resolved = {"alerts": [{**payload["alerts"][0], "status": "resolved", "endsAt": datetime.now(timezone.utc).isoformat()}]}
    closed = api("POST", "/api/alerts", resolved, token=token)
    return {"first_created": len(first.get("created", [])), "second_created": len(second.get("created", [])),
            "second_refreshed": len(second.get("refreshed", [])), "resolved": len(closed.get("resolved", [])),
            "deduplicated": len(first.get("created", [])) == 1 and not second.get("created") and len(second.get("refreshed", [])) == 1}


def failed_backup_heartbeat(args):
    """A supervised activity reports failure: no safe automatic action, so it escalates once to an incident."""
    api("POST", "/api/operations/heartbeats/failure-matrix", {"status": "failed", "detail": {"reason": "injected"},
                                                              "deadline_seconds": 60})
    event, took = wait(lambda: (lambda e: e if e and e["status"] == "escalated" else None)(open_event("heartbeat_failed")), 180)
    api("POST", "/api/operations/heartbeats/failure-matrix", {"status": "ok", "deadline_seconds": 86400})
    cleared, clear_s = wait(lambda: open_event("heartbeat_failed") is None, 180)
    # The activity existed only for this scenario: retire it, or it reports overdue a day later.
    api("DELETE", "/api/operations/heartbeats/failure-matrix")
    return {"detected": bool(event), "escalated": bool(event and event["status"] == "escalated"),
            "incident_opened": bool(event and event.get("incident_id")), "time_to_escalate_s": took,
            "cleared_after_recovery": bool(cleared), "time_to_clear_s": clear_s}


SCENARIOS = {
    "duplicate-alerts": duplicate_alerts,
    "failed-heartbeat": failed_backup_heartbeat,
    "stalled-generation": stalled_generation,
    "http-503": lambda a: chaos_mode("http503", "rollback", a),
    "wrong-output-http-200": lambda a: chaos_mode("wrong-output", "rollback", a),
    "ollama-unavailable": ollama_unavailable,
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenarios", default=",".join(SCENARIOS))
    parser.add_argument("--approve", action="store_true")
    args = parser.parse_args()
    lock = open(LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("another chaos experiment holds " + LOCK + "; refusing to overlap")
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, on_signal)
    results = {}
    for name in args.scenarios.split(","):
        try:
            results[name] = SCENARIOS[name](args)
        except Interrupted:
            raise
        except Exception as exc:
            results[name] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
        print(json.dumps({"scenario": name, **results[name]}), flush=True)
    print(json.dumps({"summary": {n: r.get("recovered", r.get("deduplicated", r.get("escalated"))) for n, r in results.items()}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
