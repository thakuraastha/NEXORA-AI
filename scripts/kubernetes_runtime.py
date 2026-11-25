"""Only loopback port forwards live on the host; all NEXORA workloads run in Kubernetes."""

import json
import os
import subprocess
import sys
import time
from scripts.local_runtime import identity, owned, listening
from backend.core.config import ROOT

SERVICES = {
    "backend": ("nexora", "nexora-backend", 18000, 8000),
    "frontend": ("nexora", "nexora-frontend", 8501, 8501),
    "preview": ("nexora", "project-14-preview", 18080, 8000),
    "browser_preview": ("nexora", "project-15-preview", 18081, 8000),
    "prometheus": ("monitoring", "nexora-monitoring-kube-pro-prometheus", 19090, 9090),
    "grafana": ("monitoring", "nexora-monitoring-grafana", 13000, 80),
    "ollama": ("nexora", "ollama", 11435, 11434),
}


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    runtime = ROOT / "data/runtime"
    runtime.mkdir(exist_ok=True)
    path = runtime / "kubernetes-forwards.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    for name, (ns, svc, port, target) in SERVICES.items():
        record = state.get(name)
        if action == "start" and name == "ollama":
            result = subprocess.run(
                [
                    "kubectl",
                    "--kubeconfig=" + str(ROOT / "data/k3s-kubeconfig"),
                    "-n",
                    ns,
                    "get",
                    "deployment",
                    "ollama",
                    "-o",
                    "jsonpath={.spec.replicas}",
                ],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            if result.returncode == 0 and result.stdout.strip() == "0":
                if owned(record):
                    os.kill(record["pid"], 15)
                state.pop(name, None)
                print("ollama: paused to save resources · start models when needed")
                continue
        if action == "start" and owned(record) and not listening(port):
            os.kill(record["pid"], 15)
            state.pop(name, None)
            record = None
        if action == "start" and not owned(record):
            if listening(port):
                print(name + ": port occupied; left untouched")
                continue
            with (runtime / ("k8s-" + name + ".log")).open("a") as log:
                p = subprocess.Popen(
                    [
                        "kubectl",
                        "--kubeconfig=" + str(ROOT / "data/k3s-kubeconfig"),
                        "-n",
                        ns,
                        "port-forward",
                        "--address",
                        "127.0.0.1",
                        "service/" + svc,
                        f"{port}:{target}",
                    ],
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                )
            state[name] = {"pid": p.pid, "identity": identity(p.pid), "port": port}
            deadline = time.monotonic() + 3
            while p.poll() is None and not listening(port) and time.monotonic() < deadline:
                time.sleep(0.1)
        elif action == "stop" and owned(record):
            os.kill(record["pid"], 15)
            state.pop(name, None)
        print(
            name
            + ": "
            + (
                "forwarded"
                if owned(state.get(name)) and listening(port)
                else "starting"
                if owned(state.get(name))
                else "not forwarded"
            )
            + f" · localhost:{port} → Kubernetes/{ns}/{svc}"
        )
    path.write_text(json.dumps(state, indent=2))


if __name__ == "__main__":
    main()
