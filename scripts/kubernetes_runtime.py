"""Only loopback port forwards live on the host; all NEXORA workloads run in Kubernetes."""

import json
import os
import subprocess
import sys
from scripts.local_runtime import identity, owned, listening
from backend.core.config import ROOT

SERVICES = {
    "backend": ("nexora", "nexora-backend", 18000, 8000),
    "frontend": ("nexora", "nexora-frontend", 8501, 8501),
    "preview": ("nexora", "project-14-preview", 18080, 8000),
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
        elif action == "stop" and owned(record):
            os.kill(record["pid"], 15)
            state.pop(name, None)
        print(
            name
            + ": "
            + ("forwarded" if owned(state.get(name)) else "not forwarded")
            + f" · localhost:{port} → Kubernetes/{ns}/{svc}"
        )
    path.write_text(json.dumps(state, indent=2))


if __name__ == "__main__":
    main()
