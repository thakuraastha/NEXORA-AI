#!/usr/bin/env python3
"""Start/inspect/stop NEXORA's local services without touching unrelated processes."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "data/runtime"
PYTHON = str(ROOT / ".venv/bin/python")
API_PORT = int(os.getenv("NEXORA_API_PORT", "18000"))
SERVICES = {
    "backend": (
        [PYTHON, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(API_PORT)],
        API_PORT,
    ),
    "frontend": (
        [
            PYTHON,
            "-m",
            "streamlit",
            "run",
            "frontend/app.py",
            "--server.address",
            "127.0.0.1",
            "--server.port",
            "8501",
            "--browser.gatherUsageStats",
            "false",
        ],
        8501,
    ),
}
for name, namespace, service, port, target in [
    ("sample", "nexora", "nexora-app", 18080, 8000),
    ("prometheus", "monitoring", "nexora-monitoring-kube-pro-prometheus", 19090, 9090),
    ("grafana", "monitoring", "nexora-monitoring-grafana", 13000, 80),
    ("metrics-bridge", "monitoring", "nexora-metrics-bridge", 19191, 9091),
]:
    SERVICES[name] = (
        [
            "kubectl",
            "--kubeconfig=" + str(ROOT / "data/admin-kubeconfig"),
            "-n",
            namespace,
            "port-forward",
            "--address",
            "127.0.0.1",
            "service/" + service,
            f"{port}:{target}",
        ],
        port,
    )


def identity(pid):
    result = subprocess.run(["ps", "-p", str(pid), "-o", "lstart="], capture_output=True, text=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else ""


def owned(record):
    return bool(record and record.get("identity") and identity(record["pid"]) == record["identity"])


def listening(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["start", "status", "stop"])
    args = parser.parse_args()
    RUNTIME.mkdir(parents=True, exist_ok=True)
    state_path = RUNTIME / "processes.json"
    with (RUNTIME / "manager.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = json.loads(state_path.read_text()) if state_path.exists() else {}
        env = {**os.environ, "BACKEND_URL": f"http://127.0.0.1:{API_PORT}"}
        for name, (command, port) in SERVICES.items():
            record = state.get(name)
            if args.action == "start" and not owned(record):
                if listening(port):
                    print(f"{name}: port {port} is occupied by another process; left untouched")
                    continue
                with (RUNTIME / f"{name}.log").open("a") as log:
                    process = subprocess.Popen(
                        command,
                        cwd=ROOT,
                        env=env,
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                    )
                record = {"pid": process.pid, "identity": identity(process.pid), "port": port}
                state[name] = record
            elif args.action == "stop" and owned(record):
                os.kill(record["pid"], signal.SIGTERM)
                state.pop(name, None)
            if args.action == "start":
                deadline = time.monotonic() + 15
                while owned(record) and not listening(port) and time.monotonic() < deadline:
                    time.sleep(0.2)
            status = "running" if owned(state.get(name)) and listening(port) else "stopped"
            print(f"{name}: {status} · http://127.0.0.1:{port} · log data/runtime/{name}.log")
        state_path.write_text(json.dumps(state, indent=2))


if __name__ == "__main__":
    main()
