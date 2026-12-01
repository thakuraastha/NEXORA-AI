#!/usr/bin/env python3
"""Git-based rollback for a manual-sync Argo CD Application, through the Kubernetes API only.

    python scripts/gitops_rollback.py nexora-platform-chart <40-hex commit SHA>            # dry run
    python scripts/gitops_rollback.py nexora-platform-chart <40-hex commit SHA> --confirm  # act

Rolling back means pinning spec.source.targetRevision to a reviewed commit and requesting one sync of
exactly that revision (the Application's `operation` field, which the Argo CD controller executes).
No argocd CLI and no Argo CD API token: the operator's own kubeconfig must allow patching
argoproj.io/applications in the argocd namespace (NEXORA's nexora-gitops-reader role cannot).
Dry run is the default; nothing is changed without --confirm. Nothing is printed but JSON.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
GROUP, VERSION, PLURAL = "argoproj.io", "v1alpha1", "applications"
NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
SHA = re.compile(r"[a-f0-9]{40}")
# Detection only (kubernetes/gitops/application.yaml): syncing it would compete with Cloud Build.
DETECTION_ONLY = {"nexora-cluster-config"}


class RollbackError(Exception):
    pass


def validate(name, revision):
    if not NAME.fullmatch(name or ""):
        raise RollbackError("Application name must be a Kubernetes resource name")
    if not SHA.fullmatch(revision or "") or set(revision) == {"0"}:
        raise RollbackError("Revision must be a full 40-character lowercase commit SHA")
    if name in DETECTION_ONLY:
        raise RollbackError(f"{name} is detection-only and must never be synced")


def commit_exists(revision):
    """True when the commit is in the local clone (a typo or an unfetched SHA is refused)."""
    result = subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", f"{revision}^{{commit}}"],
                            capture_output=True, timeout=30, check=False)
    return result.returncode == 0


def plan(app, revision, user):
    source = app.get("spec", {}).get("source")
    if not source:
        raise RollbackError("Application has no single spec.source to pin (multi-source is not supported)")
    if app.get("operation") or app.get("status", {}).get("operationState", {}).get("phase") == "Running":
        raise RollbackError("A sync operation is already in progress; wait for it to finish")
    if app.get("spec", {}).get("syncPolicy", {}).get("automated") is not None:
        raise RollbackError("Application has automated sync; rollback is for manual-sync Applications only")
    return {
        "spec": {"source": {"targetRevision": revision}},
        "operation": {"initiatedBy": {"username": user}, "info": [{"name": "reason", "value": "gitops_rollback"}],
                      "sync": {"revision": revision}},
    }


def rollback(api, name, revision, namespace="argocd", confirm=False, user="nexora-gitops-rollback",
             exists=commit_exists):
    validate(name, revision)
    if not exists(revision):
        raise RollbackError("Commit not found in the local clone; fetch it or check the SHA")
    app = api.get_namespaced_custom_object(GROUP, VERSION, namespace, PLURAL, name)
    patch = plan(app, revision, user)
    report = {"application": name, "namespace": namespace,
              "current_revision": app["spec"]["source"].get("targetRevision"),
              "target_revision": revision, "patch": patch, "applied": False}
    if confirm:
        # One merge patch: the pinned revision and the sync request land together or not at all.
        api.patch_namespaced_custom_object(GROUP, VERSION, namespace, PLURAL, name, patch)
        report["applied"] = True
    return report


def kubernetes_api():
    from kubernetes import client, config

    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()
    return client.CustomObjectsApi()


def main(argv=None, api_factory=kubernetes_api, exists=commit_exists):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("application")
    parser.add_argument("revision", help="full 40-character commit SHA to roll back to")
    parser.add_argument("--namespace", default="argocd")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True, help="show the patch only (default)")
    mode.add_argument("--confirm", action="store_true", help="patch the Application and request the sync")
    args = parser.parse_args(argv)
    try:
        validate(args.application, args.revision)  # before any cluster connection is made
        report = rollback(api_factory(),args.application, args.revision, args.namespace, args.confirm, exists=exists)
    except RollbackError as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
