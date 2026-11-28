#!/usr/bin/env python3
"""Standalone kubectl release with a cluster-wide operation lock and verified recovery.
Use the API mode in CD to also record events in the platform SQLite database.
"""

import argparse
import copy
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("name")
parser.add_argument("image")
parser.add_argument("--namespace", default="nexora")
parser.add_argument("--kubeconfig", default=str(Path(__file__).resolve().parents[1] / "data/k3s-kubeconfig"))
parser.add_argument("--timeout", type=int, default=120, help="Seconds allowed for each kubectl call")
args = parser.parse_args()
if not Path(args.kubeconfig).is_file():
    parser.error(f"Kubeconfig {args.kubeconfig} not found; pass --kubeconfig explicitly (the current context is never used)")
if not re.fullmatch(r"ghcr\.io/[a-z0-9._/-]+:[a-f0-9]{40}", args.image):
    parser.error("Require GHCR image tagged with full commit SHA")


def kubectl(*cmd, stdin=None):
    return subprocess.run(
        ["kubectl", "--kubeconfig=" + args.kubeconfig, "-n", args.namespace, *cmd], input=stdin,
        text=True,
        check=True,
        capture_output=True,
        timeout=args.timeout + 30,
    ).stdout


def verify():
    kubectl("rollout", "status", "deployment/" + args.name, f"--timeout={args.timeout}s")
    value = json.loads(kubectl("get", "deployment", args.name, "-o", "json"))
    s = value.get("status", {})
    n = value["spec"].get("replicas", 1)
    if not (
        n > 0
        and s.get("observedGeneration", 0) >= value["metadata"]["generation"]
        and all(s.get(k, 0) == n for k in ["replicas", "updatedReplicas", "readyReplicas", "availableReplicas"])
    ):
        raise RuntimeError("Readiness not verified")
    return value


stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
lock = {
    "apiVersion": "coordination.k8s.io/v1",
    "kind": "Lease",
    "metadata": {"name": "nexora-operation-lock"},
    # A duration lets the platform controller reclaim this lock if the script is killed.
    "spec": {
        "holderIdentity": "standalone-release:" + args.name,
        "leaseDurationSeconds": max(600, 3 * args.timeout + 120),
        "acquireTime": stamp,
        "renewTime": stamp,
    },
}
owned = json.loads(kubectl("create", "-f", "-", "-o", "json", stdin=json.dumps(lock)))["metadata"]["uid"]
try:
    before = verify()
    previous = copy.deepcopy(before["spec"]["template"])
    updated = copy.deepcopy(previous)
    for container in updated["spec"]["containers"]:
        if container["name"] == "app":
            container["image"] = args.image
    patch = {
        "metadata": {"annotations": {"nexora.ai/healthy-template": json.dumps(previous)}},
        "spec": {"template": updated},
    }
    kubectl("patch", "deployment", args.name, "--type=merge", "-p", json.dumps(patch))
    try:
        verify()
        print(json.dumps({"status": "healthy", "image": args.image}))
    except (subprocess.CalledProcessError, RuntimeError):
        kubectl("patch", "deployment", args.name, "--type=merge", "-p", json.dumps({"spec": {"template": previous}}))
        try:
            verify()
            print(json.dumps({"status": "deployment_failed", "recovery": "verified"}))
        except (subprocess.CalledProcessError, RuntimeError):
            print(json.dumps({"status": "deployment_failed", "recovery": "rollback_failed"}))
        sys.exit(1)
finally:
    # Never delete a lock another operation took over after this one expired.
    current = json.loads(kubectl("get", "lease", "nexora-operation-lock", "-o", "json", "--ignore-not-found") or "{}")
    if current.get("metadata", {}).get("uid") == owned:
        kubectl("delete", "lease", "nexora-operation-lock", "--ignore-not-found")
