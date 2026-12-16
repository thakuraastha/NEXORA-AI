"""Verify a restored platform Deployment with NEXORA's phased rollout verifier (startup, readiness, stability).

Run by deploy/gcp/deploy_on_vm.sh after a fenced rollback, before scripts/ci/verify_rollout.py checks the digest,
HTTP health and the functional self-test. A bare `kubectl rollout status` accepts a release that is Ready for one
moment; this follows it through backend/services/rollout_verification.py with the same failure classes as an
application release, so a restored template that crash-loops or loses readiness is rollback_failed.

  verify_recovery.py NAME

Deadlines (seconds) come from NEXORA_RECOVERY_STARTUP / _READINESS / _STABILIZATION (defaults 180 / 60 / 20,
together within Cloud Build's 900 s kill grace for two Deployments). Prints the outcome as JSON; exit 0 when the
verifier accepted the restored release, 1 otherwise.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.services.rollout_verification import RolloutDeadlines, verify_rollout  # noqa: E402

NAMESPACE = "nexora"


def kubectl_json(*args):
    done = subprocess.run(["kubectl", "-n", NAMESPACE, *args, "-o", "json"], capture_output=True, text=True, timeout=30)
    if done.returncode != 0:
        raise RuntimeError(f"kubectl {args[0]} {args[1]} failed")
    return json.loads(done.stdout)


def snapshot(name, read=kubectl_json):
    """One observation in the shape KubernetesService.rollout_snapshot returns."""
    deployment = read("get", "deployment", name)
    selector = ",".join(f"{k}={v}" for k, v in deployment["spec"]["selector"]["matchLabels"].items())
    result = {"deployment": deployment, "replica_sets": [], "pods": [], "events": [], "errors": []}
    try:
        result["replica_sets"] = read("get", "replicasets", "-l", selector)["items"]
    except Exception as exc:
        result["errors"].append(f"replicasets unavailable ({type(exc).__name__})")
    result["pods"] = read("get", "pods", "-l", selector)["items"]
    names = {name} | {p["metadata"]["name"] for p in result["pods"]} | {r["metadata"]["name"] for r in result["replica_sets"]}
    try:
        events = read("get", "events")["items"]
        result["events"] = [e for e in events if (e.get("involvedObject") or {}).get("name") in names][-30:]
    except Exception as exc:
        result["errors"].append(f"events unavailable ({type(exc).__name__})")
    return result


class Observer:
    def __init__(self, read=kubectl_json):
        self.read = read

    def rollout_snapshot(self, name):
        return snapshot(name, self.read)


def deadlines():
    env = os.environ.get
    return RolloutDeadlines(float(env("NEXORA_RECOVERY_STARTUP", 180)), float(env("NEXORA_RECOVERY_READINESS", 60)),
                            float(env("NEXORA_RECOVERY_STABILIZATION", 20)))


def main(argv, observer=None, **kwargs):
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    outcome = verify_rollout(observer or Observer(), argv[0], deadlines(), poll_seconds=3.0, **kwargs)
    classification = outcome.classification
    print(json.dumps({"deployment": argv[0], "accepted": outcome.accepted, "class": classification.failure_class,
                      "phase": classification.phase, "evidence": classification.evidence[:5],
                      "timings": outcome.timings}))
    return 0 if outcome.accepted else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
