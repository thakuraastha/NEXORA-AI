"""Bounded image retention for the single K3s node.

Every platform deploy pulls a new NEXORA platform and validation image into containerd and nothing ever
removed the old ones, so the disk grows with every release. This removes only cached NEXORA images
(nexora/platform, nexora/validation) that nothing in the cluster references any more.

An image stays if any Pod, ReplicaSet, Deployment, StatefulSet, DaemonSet, Job, CronJob or Argo Rollout in
any namespace names it, or if it is passed on the command line (the release being deployed). That keeps
every rollback target: Kubernetes keeps old ReplicaSets (revisionHistoryLimit), self-healing rolls back to
their templates, and the node has no registry credentials of its own to pull a removed image again.

Usage: prune_images.py [--dry-run] IMAGE@sha256:... [...]   Prints one JSON summary line.
"""
import argparse
import json
import subprocess
import sys

REPOSITORIES = ("/nexora/platform", "/nexora/validation")
KINDS = "pods,replicasets,deployments,statefulsets,daemonsets,jobs,cronjobs"


def run(*args):
    return subprocess.run(args, capture_output=True, text=True, check=True, timeout=120).stdout


def images_in(value):
    """Every string under an "image" key, at any depth of a Kubernetes object list."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "image" and isinstance(item, str):
                yield item
            else:
                yield from images_in(item)
    elif isinstance(value, list):
        for item in value:
            yield from images_in(item)


def referenced():
    refs = set(images_in(json.loads(run("kubectl", "get", KINDS, "-A", "-o", "json"))))
    try:  # Argo Rollouts keeps its own ReplicaSets, but the Rollout template is the source of truth.
        refs |= set(images_in(json.loads(run("kubectl", "get", "rollouts.argoproj.io", "-A", "-o", "json"))))
    except subprocess.CalledProcessError:
        pass  # CRD not installed
    return refs


def ours(image):
    return any(ref.split("@")[0].split(":")[0].endswith(REPOSITORIES)
               for ref in (image.get("repoDigests") or []) + (image.get("repoTags") or []))


def in_use(image, refs):
    names = set(image.get("repoDigests") or []) | set(image.get("repoTags") or [])
    digests = {name.split("@", 1)[1] for name in names if "@" in name}
    return bool(names & refs) or any("@" in ref and ref.split("@", 1)[1] in digests for ref in refs)


def plan(cached, refs):
    keep, remove = [], []
    for image in cached:
        if not ours(image):
            continue
        (keep if in_use(image, refs) else remove).append(image)
    return keep, remove


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("keep", nargs="*", help="images that must stay (the release being deployed)")
    args = parser.parse_args(argv)
    refs = referenced() | set(args.keep)
    cached = json.loads(run("k3s", "crictl", "images", "-o", "json")).get("images", [])
    keep, remove = plan(cached, refs)
    removed, freed, failed = [], 0, []
    for image in remove:
        if not args.dry_run:
            try:
                run("k3s", "crictl", "rmi", image["id"])
            except subprocess.CalledProcessError as exc:  # e.g. a container started using it meanwhile
                failed.append({"id": image["id"][:19], "error": (exc.stderr or "")[:200]})
                continue
        removed.append(image["id"][:19])
        freed += int(image.get("size") or 0)
    print(json.dumps({"dry_run": args.dry_run, "kept": len(keep), "removed": len(removed),
                      "freed_mb": round(freed / 1e6), "failed": failed}))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
