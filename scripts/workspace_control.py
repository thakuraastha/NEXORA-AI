"""Daily controls for this existing Kubernetes workspace; no host app servers."""

import argparse
import base64
import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KUBE = ["kubectl", "--kubeconfig=" + str(ROOT / "data/k3s-kubeconfig")]
VM = "nexora-k8s"


def run(args, **kwargs):
    return subprocess.run(args, cwd=ROOT, check=True, **kwargs)


def vm_state():
    result = run(["limactl", "list", VM, "--json"], capture_output=True, text=True)
    rows = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    return next((row for row in rows if row.get("name") == VM), {})


def forwards(action):
    run([sys.executable, "-m", "scripts.kubernetes_runtime", action])


def power(enabled):
    # Read only the existing workspace credential into memory; never print it.
    result = run(
        KUBE + ["-n", "nexora", "get", "secret", "nexora-settings", "-o", "jsonpath={.data.ADMIN_TOKEN}"],
        capture_output=True,
    )
    token = base64.b64decode(result.stdout).decode()
    request = urllib.request.Request(
        "http://127.0.0.1:18000/api/deployments/ollama/power",
        data=json.dumps({"enabled": enabled}).encode(),
        method="POST",
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            print("Models:", json.load(response)["state"])
    except urllib.error.HTTPError as exc:
        detail = json.load(exc).get("detail", "Workspace action unavailable")
        raise SystemExit(str(detail)) from None
    except urllib.error.URLError:
        raise SystemExit("Start the workspace first: python -m scripts.workspace_control start") from None
    if enabled:
        run(KUBE + ["-n", "nexora", "rollout", "status", "deployment/ollama", "--timeout=90s"])
    forwards("start")


def ensure_apparmor_profile():
    # Ollama and the backend reference the Localhost profile nexora-workload; a pod
    # cannot start until the node has it loaded (it persists in /etc/apparmor.d).
    loaded = subprocess.run(
        ["limactl", "shell", VM, "--", "sudo", "grep", "-q", "^nexora-workload ", "/sys/kernel/security/apparmor/profiles"],
        capture_output=True,
    )
    if loaded.returncode != 0:
        run([str(ROOT / "scripts/apparmor_profile.sh")])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["start", "stop", "status", "models-on", "models-off"])
    action = parser.parse_args().action
    if action in ["models-on", "models-off"]:
        power(action == "models-on")
        return
    state = vm_state()
    if action == "stop":
        forwards("stop")
        if state.get("status") == "Running":
            run(["limactl", "stop", VM])
        print("NEXORA stopped. Persistent source, history and model volumes are retained.")
    elif action == "start":
        if state.get("status") != "Running":
            run(["limactl", "start", VM, "--tty=false"])
            # A fresh daily start uses light mode; explicit models-on enables AI.
            run(KUBE + ["wait", "--for=condition=Ready", "node", "--all", "--timeout=120s"])
            run(KUBE + ["-n", "nexora", "scale", "deployment/ollama", "--replicas=0"])
        ensure_apparmor_profile()
        run(KUBE + ["-n", "nexora", "rollout", "status", "deployment/nexora-backend", "--timeout=120s"])
        run(KUBE + ["-n", "nexora", "rollout", "status", "deployment/nexora-frontend", "--timeout=120s"])
        # Right after a VM boot the Deployments still report their pre-shutdown status while
        # the restarted pods come up, so wait for the pods themselves before forwarding.
        for namespace, selector in [
            ("nexora", "app in (nexora-backend,nexora-frontend)"),
            ("monitoring", "app.kubernetes.io/name in (grafana,prometheus)"),
        ]:
            # Only running pods: a finished pod from an old ReplicaSet never becomes Ready.
            ready = ["wait", "--for=condition=Ready", "pod", "-l", selector, "--field-selector=status.phase=Running"]
            run(KUBE + ["-n", namespace] + ready + ["--timeout=180s"])
        forwards("start")
        print("Studio: http://127.0.0.1:8501 · Models: enable only when needed with models-on.")
    else:
        print(json.dumps({key: state.get(key) for key in ["name", "status", "cpus", "memory"]}, indent=2))
        if state.get("status") == "Running":
            run(KUBE + ["-n", "nexora", "get", "deployments"])
            forwards("status")


if __name__ == "__main__":
    main()
