"""Acquire or release the shared nexora-operation-lock Lease for a platform deployment.

The backend's application releases use the same Lease (backend/services/kubernetes_service.py).
Both sides record a duration, so a holder that was killed (VM stopped, SIGKILL after a timeout,
lost IAP session) leaves a Lease that expires instead of blocking every later deployment.
A live Lease is never taken over: contention is refused with the current holder's identity.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import subprocess
import sys

NAME = "nexora-operation-lock"
# Must outlive the VM-side deploy timeout plus its kill grace (see deploy/gcp/cloudbuild.yaml).
DURATION = 3300
# The backend treats a Lease without a recorded duration as expiring after this bound.
LEGACY_DURATION = 600
BUSY = 75


def kubectl(*args, stdin=None):
    return subprocess.run(["kubectl", "-n", "nexora", *args], input=stdin, capture_output=True, text=True, timeout=30)


def stamp(now):
    return now.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse(value):
    value = value.replace("Z", "+00:00")
    return datetime.fromisoformat(value) if value else None


def expired(lease, now):
    spec, metadata = lease.get("spec", {}), lease.get("metadata", {})
    started = parse(spec.get("renewTime") or spec.get("acquireTime") or metadata.get("creationTimestamp") or "")
    if started is None:
        return False
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    return now > started + timedelta(seconds=spec.get("leaseDurationSeconds") or LEGACY_DURATION)


def body(holder, now, resource_version=None):
    metadata = {"name": NAME, **({"resourceVersion": resource_version} if resource_version else {})}
    return json.dumps({"apiVersion": "coordination.k8s.io/v1", "kind": "Lease", "metadata": metadata,
                       "spec": {"holderIdentity": holder, "leaseDurationSeconds": DURATION,
                                "acquireTime": stamp(now), "renewTime": stamp(now)}})


def acquire(holder, now=None):
    now = now or datetime.now(timezone.utc)
    created = kubectl("create", "-f", "-", "-o", "name", stdin=body(holder, now))
    if created.returncode == 0:
        return {"lease": "acquired", "holder": holder}
    if "AlreadyExists" not in created.stderr:
        raise RuntimeError("Lease create failed: " + created.stderr.strip()[-300:])
    current = kubectl("get", "lease", NAME, "-o", "json")
    if current.returncode != 0:
        raise RuntimeError("Lease read failed: " + current.stderr.strip()[-300:])
    lease = json.loads(current.stdout)
    owner = lease.get("spec", {}).get("holderIdentity") or "unknown holder"
    if not expired(lease, now):
        print(json.dumps({"lease": "busy", "holder": owner}))
        raise SystemExit(BUSY)
    # resourceVersion makes the takeover atomic: a concurrent claimant gets a Conflict.
    replaced = kubectl("replace", "-f", "-", "-o", "name",
                       stdin=body(holder, now, lease["metadata"]["resourceVersion"]))
    if replaced.returncode != 0:
        print(json.dumps({"lease": "busy", "holder": owner, "detail": "expired lease was claimed concurrently"}))
        raise SystemExit(BUSY)
    return {"lease": "acquired", "holder": holder, "took_over_expired": owner}


def release(holder):
    current = kubectl("get", "lease", NAME, "-o", "json")
    if current.returncode != 0:
        return {"lease": "absent"}
    lease = json.loads(current.stdout)
    if lease.get("spec", {}).get("holderIdentity") != holder:
        # Never delete a Lease that another operation now owns.
        return {"lease": "held_by_other", "holder": lease.get("spec", {}).get("holderIdentity")}
    deleted = kubectl("delete", "lease", NAME, "--wait=false")
    if deleted.returncode != 0 and "NotFound" not in deleted.stderr:
        raise RuntimeError("Lease release failed: " + deleted.stderr.strip()[-300:])
    return {"lease": "released", "holder": holder}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["acquire", "release"])
    parser.add_argument("holder")
    args = parser.parse_args()
    result = acquire(args.holder) if args.action == "acquire" else release(args.holder)
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as exc:
        print(json.dumps({"lease": "error", "detail": str(exc)}), file=sys.stderr)
        raise SystemExit(1)
