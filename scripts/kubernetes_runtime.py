"""Owned loopback forwards only; application workloads run in Kubernetes."""

import fcntl
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from scripts.local_runtime import identity, owned, listening
from backend.core.config import ROOT

SERVICES = {
    "backend": ("nexora", "nexora-backend", 18000, 8000),
    "frontend": ("nexora", "nexora-frontend", 8501, 8501),
    "prometheus": ("monitoring", "nexora-monitoring-kube-pro-prometheus", 19090, 9090),
    "grafana": ("monitoring", "nexora-monitoring-grafana", 13000, 80),
    "ollama": ("nexora", "ollama", 11435, 11434),
}
HEALTH = {"frontend": "/_stcore/health", "prometheus": "/-/ready", "grafana": "/api/health", "ollama": "/api/tags"}


def configured_services(runtime, state):
    services = dict(SERVICES)
    registry = runtime / "preview-ports.json"
    ports = json.loads(registry.read_text()) if registry.exists() else {}
    for key, record in list(state.items()):
        if owned(record):
            command = subprocess.run(["ps", "-p", str(record["pid"]), "-o", "command="], capture_output=True, text=True, timeout=2).stdout
            match = re.search(r"service/(project-[0-9]+-preview)(?:\s|$)", command)
            if match:
                ports.setdefault(match[1], record["port"])
                if key != match[1]:
                    state[match[1]] = state.pop(key)
    try:
        result = subprocess.run(
            ["kubectl", "--kubeconfig=" + str(ROOT / "data/k3s-kubeconfig"), "-n", "nexora", "get", "services", "-o", "json"],
            capture_output=True, text=True, check=True, timeout=10,
        )
        for service in sorted(json.loads(result.stdout)["items"], key=lambda s: s["metadata"]["name"]):
            name = service["metadata"]["name"]
            if not re.fullmatch(r"project-[0-9]+-preview", name):
                continue
            if name not in ports:
                used = set(ports.values())
                ports[name] = next(port for port in range(18080, 19000) if port not in used and not listening(port))
            target = service["spec"]["ports"][0]["port"]
            services[name] = ("nexora", name, ports[name], target)
        registry.write_text(json.dumps(ports, indent=2))
    except (OSError, ValueError, subprocess.SubprocessError, StopIteration):
        print("Preview discovery unavailable; saved project ports will be retried on next start")
        for name, port in ports.items():
            services[name] = ("nexora", name, port, 8000)
    return services


def responding(name, port):
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}" + HEALTH.get(name, "/health"), timeout=2) as response:
            return response.status == 200
    except (urllib.error.URLError, OSError, TimeoutError):
        return False


def stop_owned(record):
    if owned(record):
        try:
            os.kill(record["pid"], 15)
        except ProcessLookupError:
            pass


def ensure_forward(name, service, state, runtime):
    ns, svc, port, target = service
    for _ in range(2):
        record = state.get(name)
        if owned(record) and listening(port) and responding(name, port):
            return True
        stop_owned(record)
        state.pop(name, None)
        # Let an owned stale listener exit before considering the port occupied.
        deadline = time.monotonic() + 1
        while owned(record) and listening(port) and time.monotonic() < deadline:
            time.sleep(0.05)
        if listening(port):
            print(name + ": port occupied; left untouched")
            return False
        with (runtime / ("k8s-" + name + ".log")).open("a") as log:
            process = subprocess.Popen(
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
        state[name] = {"pid": process.pid, "identity": identity(process.pid), "port": port}
        deadline = time.monotonic() + 3
        while process.poll() is None and not listening(port) and time.monotonic() < deadline:
            time.sleep(0.1)
        if process.poll() is None and responding(name, port):
            return True
    return False


def operate(action, runtime):
    path = runtime / "kubernetes-forwards.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    services = configured_services(runtime, state)
    for name in list(state):
        if name not in services:
            stop_owned(state.pop(name))
    for name, service in services.items():
        ns, svc, port, target = service
        if action == "start" and name == "ollama":
            try:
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
            except (OSError, subprocess.TimeoutExpired):
                result = None
            if result and result.returncode == 0 and result.stdout.strip() == "0":
                stop_owned(state.pop(name, None))
                print("ollama: paused to save resources · start models when needed")
                continue
        if action == "start":
            ready = ensure_forward(name, service, state, runtime)
        elif action == "stop":
            stop_owned(state.pop(name, None))
            ready = False
        else:
            ready = owned(state.get(name)) and listening(port)
        status = "forwarded" if ready else "starting" if owned(state.get(name)) else "not forwarded"
        print(f"{name}: {status} · localhost:{port} → Kubernetes/{ns}/{svc}")
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state, indent=2))
    temp.replace(path)


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    if action not in {"start", "stop", "status"}:
        raise SystemExit("Choose start, stop or status")
    runtime = ROOT / "data/runtime"
    runtime.mkdir(exist_ok=True)
    with (runtime / "kubernetes-forward.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        operate(action, runtime)


if __name__ == "__main__":
    main()
