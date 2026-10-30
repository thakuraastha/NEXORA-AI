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

parser = argparse.ArgumentParser()
parser.add_argument("name")
parser.add_argument("image")
parser.add_argument("--namespace", default="nexora")
args = parser.parse_args()
if not re.fullmatch(r"ghcr\.io/[a-z0-9._/-]+:[a-f0-9]{40}", args.image):
    parser.error("Require GHCR image tagged with full commit SHA")


def kubectl(*cmd, stdin=None):
    return subprocess.run(
        ["kubectl", "-n", args.namespace, *cmd], input=stdin, text=True, check=True, capture_output=True
    ).stdout


def verify():
    kubectl("rollout", "status", "deployment/" + args.name, "--timeout=120s")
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


lock = {
    "apiVersion": "coordination.k8s.io/v1",
    "kind": "Lease",
    "metadata": {"name": "nexora-operation-lock"},
    "spec": {"holderIdentity": "standalone-release"},
}
kubectl("create", "-f", "-", stdin=json.dumps(lock))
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
    kubectl("delete", "lease", "nexora-operation-lock")
