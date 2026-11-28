"""Build, import and roll out the platform image to the local K3s cluster, verified by digest.

Usage: .venv/bin/python -m scripts.rollout_platform [--tag TAG] [--skip-build]

Refuses while a generation job is active, undoes a deployment whose rollout fails,
and checks that every running backend/frontend pod reports the image ID that was
imported (the runtime image ID). Each rollout is appended to data/rollouts.jsonl.
"""

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VM = "nexora-k8s"
KUBE = ["kubectl", "--kubeconfig=" + str(ROOT / "data/k3s-kubeconfig"), "-n", "nexora"]
TARGETS = [("nexora-backend", "api"), ("nexora-frontend", "ui")]


def run(args, **kwargs):
    return subprocess.run(args, cwd=ROOT, check=True, text=True, capture_output=True, timeout=1800, **kwargs).stdout


def active_jobs():
    query = (
        "import sqlite3;print(sqlite3.connect('/app/data/nexora.db').execute("
        "\"select count(*) from generation_jobs where status in ('queued','running','saving')\").fetchone()[0])"
    )
    return int(run(KUBE + ["exec", "deploy/nexora-backend", "--", "python", "-c", query]).strip())


def image_ids(deployment):
    selector = json.loads(run(KUBE + ["get", "deploy", deployment, "-o", "json"]))["spec"]["selector"]["matchLabels"]
    labels = ",".join(f"{k}={v}" for k, v in selector.items())
    pods = json.loads(run(KUBE + ["get", "pods", "-l", labels, "--field-selector=status.phase=Running", "-o", "json"]))
    # Pods from the previous ReplicaSet can still be terminating right after rollout.
    return [
        status["imageID"]
        for pod in pods["items"]
        if not pod["metadata"].get("deletionTimestamp")
        for status in pod["status"].get("containerStatuses", [])
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tag", default=run(["git", "rev-parse", "--short", "HEAD"]).strip())
    parser.add_argument("--skip-build", action="store_true")
    args = parser.parse_args()
    image = f"localhost/nexora-platform:{args.tag}"
    if run(["git", "status", "--porcelain"]).strip():
        print("Warning: building from uncommitted changes; the tag does not identify the source exactly.")
    if not args.skip_build:
        print(f"Building {image} ...")
        run(["docker", "build", "-q", "-f", "kubernetes/platform/Containerfile", "-t", image, "."])
    built = run(["docker", "image", "inspect", image, "--format", "{{.Id}}"]).strip()
    print(f"Importing {image} ({built[:19]}) into the cluster ...")
    # docker save | ctr import, connected directly without a shell.
    save = subprocess.Popen(["docker", "save", image], stdout=subprocess.PIPE, cwd=ROOT)
    try:
        subprocess.run(
            ["limactl", "shell", VM, "--", "sudo", "k3s", "ctr", "-n", "k8s.io", "images", "import", "-"],
            stdin=save.stdout, check=True, cwd=ROOT, capture_output=True, timeout=1800,
        )
    finally:
        save.stdout.close()
        if save.wait(timeout=120) != 0:
            sys.exit(f"docker save {image} failed")
    runtime = json.loads(run(["limactl", "shell", VM, "--", "sudo", "k3s", "crictl", "inspecti", "-o", "json", image]))
    runtime_id = runtime["status"]["id"]
    if active_jobs():
        sys.exit("A generation job is active; retry the rollout when it finishes.")
    previous = {}
    for deployment, container in TARGETS:
        spec = json.loads(run(KUBE + ["get", "deploy", deployment, "-o", "json"]))
        previous[deployment] = spec["spec"]["template"]["spec"]["containers"][0]["image"]
        if previous[deployment] == image:
            # Same tag re-imported: the spec does not change, so restart to pick up the new image.
            run(KUBE + ["rollout", "restart", f"deploy/{deployment}"])
        else:
            run(KUBE + ["set", "image", f"deploy/{deployment}", f"{container}={image}"])
        try:
            run(KUBE + ["rollout", "status", f"deploy/{deployment}", "--timeout=240s"])
        except subprocess.CalledProcessError:
            run(KUBE + ["rollout", "undo", f"deploy/{deployment}"])
            sys.exit(f"{deployment} did not become ready; rolled back to {previous[deployment]}")
        reported = image_ids(deployment)
        if not reported or any(value != runtime_id for value in reported):
            run(KUBE + ["rollout", "undo", f"deploy/{deployment}"])
            sys.exit(f"{deployment} pods report {reported}, not the imported image {runtime_id}; rolled back")
        print(f"{deployment}: running {image}, image ID verified")
    record = {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "image": image,
        "build_digest": built,
        "runtime_image_id": runtime_id,
        "previous": previous,
    }
    with (ROOT / "data/rollouts.jsonl").open("a") as log:
        log.write(json.dumps(record) + "\n")
    subprocess.run([sys.executable, "-m", "scripts.workspace_control", "start"], cwd=ROOT, check=False)


if __name__ == "__main__":
    main()
