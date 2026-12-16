"""Acquire or release the shared nexora-operation-lock Lease for a platform deployment.

The backend's application releases use the same Lease (backend/services/kubernetes_service.py).
Both sides record a duration, so a holder that was killed (VM stopped, SIGKILL after a timeout,
lost IAP session) leaves a Lease that expires instead of blocking every later deployment.
A live Lease is never taken over: contention is refused with the current holder's identity. The one exception
is a holder the caller has proven dead (--takeover-dead): a platform deploy on this VM that left a "started"
journal entry and no outcome, while the caller holds the VM's deploy flock, cannot still be running.

Every change is conditioned on what was just read, so no check-then-act race remains:
  acquire   create, or replace an expired (or proven-dead) Lease with its resourceVersion
  renew     replace our own Lease with its resourceVersion (ownership proof before a write); exit 76 when lost
  fence     renew, then stamp the next nexora.io/fence token on each Deployment, conditioned on its
            resourceVersion; the tokens are written to STATE/NAME.fence for the fenced rollback
  release   delete our own Lease with uid + resourceVersion preconditions (DeleteOptions), never another's
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys

NAME = "nexora-operation-lock"
# Must outlive the VM-side deploy timeout plus its kill grace (see deploy/gcp/cloudbuild.yaml).
DURATION = 3300
# The backend treats a Lease without a recorded duration as expiring after this bound.
LEGACY_DURATION = 600
BUSY = 75
FENCED = 76
FENCE = "nexora.io/fence"
FENCE_HOLDER = "nexora.io/fence-holder"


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


def body(holder, now, resource_version=None, acquired=None):
    metadata = {"name": NAME, **({"resourceVersion": resource_version} if resource_version else {})}
    return json.dumps({"apiVersion": "coordination.k8s.io/v1", "kind": "Lease", "metadata": metadata,
                       "spec": {"holderIdentity": holder, "leaseDurationSeconds": DURATION,
                                "acquireTime": acquired or stamp(now), "renewTime": stamp(now)}})


def read():
    current = kubectl("get", "lease", NAME, "-o", "json")
    if current.returncode != 0:
        if "NotFound" in current.stderr:
            return None
        raise RuntimeError("Lease read failed: " + current.stderr.strip()[-300:])
    return json.loads(current.stdout)


def acquire(holder, now=None, dead=()):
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
    if not expired(lease, now) and owner not in dead:
        print(json.dumps({"lease": "busy", "holder": owner}))
        raise SystemExit(BUSY)
    # resourceVersion makes the takeover atomic: a concurrent claimant gets a Conflict.
    replaced = kubectl("replace", "-f", "-", "-o", "name",
                       stdin=body(holder, now, lease["metadata"]["resourceVersion"]))
    if replaced.returncode != 0:
        print(json.dumps({"lease": "busy", "holder": owner, "detail": "expired lease was claimed concurrently"}))
        raise SystemExit(BUSY)
    if owner in dead and not expired(lease, now):
        return {"lease": "acquired", "holder": holder, "took_over_dead": owner}
    return {"lease": "acquired", "holder": holder, "took_over_expired": owner}


def lost(detail):
    print(json.dumps({"lease": "fenced_out", "detail": detail}))
    raise SystemExit(FENCED)


def renew(holder, now=None):
    """Prove and extend ownership right before a write. Exit FENCED when the Lease is gone, held by another
    holder, already expired, or replaced while renewing."""
    now = now or datetime.now(timezone.utc)
    lease = read()
    if lease is None:
        lost("the operation Lease no longer exists")
    owner = lease.get("spec", {}).get("holderIdentity")
    if owner != holder:
        lost(f"the operation Lease is held by {owner or 'unknown holder'}")
    if expired(lease, now):
        lost("the operation Lease expired before it was renewed")
    replaced = kubectl("replace", "-f", "-", "-o", "name", stdin=body(
        holder, now, lease["metadata"]["resourceVersion"], lease.get("spec", {}).get("acquireTime")))
    if replaced.returncode != 0:
        lost("the operation Lease changed while it was being renewed")
    return {"lease": "renewed", "holder": holder}


def pointer(key):
    return "/metadata/annotations/" + key.replace("~", "~0").replace("/", "~1")


def token_of(deployment):
    value = str(((deployment.get("metadata") or {}).get("annotations") or {}).get(FENCE, ""))
    return int(value) if value.isdigit() else 0


def fence(holder, state, names, attempts=5):
    """Claim the next fence token on each Deployment for this deploy (renews the Lease first)."""
    renew(holder)
    claimed = {}
    for name in names:
        for _ in range(attempts):
            got = kubectl("get", "deployment", name, "-o", "json")
            if got.returncode != 0:
                if "NotFound" in got.stderr:
                    break  # first installation: nothing to fence yet
                raise RuntimeError(f"{name}: read failed: " + got.stderr.strip()[-300:])
            deployment = json.loads(got.stdout)
            metadata = deployment.get("metadata") or {}
            token = token_of(deployment) + 1
            operations = [{"op": "test", "path": "/metadata/resourceVersion", "value": metadata.get("resourceVersion")}]
            if metadata.get("annotations"):
                operations += [{"op": "add", "path": pointer(FENCE), "value": str(token)},
                               {"op": "add", "path": pointer(FENCE_HOLDER), "value": holder}]
            else:
                operations.append({"op": "add", "path": "/metadata/annotations",
                                   "value": {FENCE: str(token), FENCE_HOLDER: holder}})
            done = kubectl("patch", "deployment", name, "--type=json", "-p", json.dumps(operations))
            if done.returncode == 0:
                (Path(state) / f"{name}.fence").write_text(str(token))
                claimed[name] = token
                break
        else:
            lost(f"{name}: could not claim a fence token (it kept changing)")
    return {"fence": claimed, "holder": holder}


def release(holder):
    lease = read()
    if lease is None:
        return {"lease": "absent"}
    if lease.get("spec", {}).get("holderIdentity") != holder:
        # Never delete a Lease that another operation now owns.
        return {"lease": "held_by_other", "holder": lease.get("spec", {}).get("holderIdentity")}
    metadata = lease["metadata"]
    # Deletes exactly the object just read: a takeover in between changes uid/resourceVersion and gets a Conflict.
    options = {"kind": "DeleteOptions", "apiVersion": "v1",
               "preconditions": {"uid": metadata.get("uid"), "resourceVersion": metadata.get("resourceVersion")}}
    deleted = kubectl("delete", "--raw", f"/apis/coordination.k8s.io/v1/namespaces/nexora/leases/{NAME}", "-f", "-",
                      stdin=json.dumps(options))
    if deleted.returncode != 0:
        if "NotFound" in deleted.stderr:
            return {"lease": "absent"}
        if "Conflict" in deleted.stderr or "precondition" in deleted.stderr.lower():
            return {"lease": "held_by_other", "detail": "the Lease changed after it was read"}
        raise RuntimeError("Lease release failed: " + deleted.stderr.strip()[-300:])
    return {"lease": "released", "holder": holder}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["acquire", "renew", "fence", "release"])
    parser.add_argument("holder")
    parser.add_argument("rest", nargs="*", help="fence: STATE_DIR DEPLOYMENT...")
    parser.add_argument("--takeover-dead", action="append", default=[],
                        help="acquire: holder proven dead (its run left a started entry and no outcome)")
    args = parser.parse_args()
    if args.action == "acquire":
        result = acquire(args.holder, dead=tuple(h for h in args.takeover_dead if h))
    elif args.action == "renew":
        result = renew(args.holder)
    elif args.action == "fence":
        if len(args.rest) < 2:
            parser.error("fence needs STATE_DIR and at least one Deployment")
        result = fence(args.holder, args.rest[0], args.rest[1:])
    else:
        result = release(args.holder)
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as exc:
        print(json.dumps({"lease": "error", "detail": str(exc)}), file=sys.stderr)
        raise SystemExit(1)
