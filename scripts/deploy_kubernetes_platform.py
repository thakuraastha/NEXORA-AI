"""Migrate the local SQLite workspace into an already bootstrapped containerd cluster.

Credentials go directly into a Kubernetes Secret and are never printed or written to a manifest.
"""

import json
import sqlite3
import subprocess
from kubernetes import client, config
from backend.core.config import ROOT, settings


def upsert(core, kind, name, body):
    create = getattr(core, "create_namespaced_" + kind)
    replace = getattr(core, "replace_namespaced_" + kind)
    try:
        create("nexora", body)
    except client.exceptions.ApiException as exc:
        if exc.status != 409:
            raise
        replace(name, "nexora", body)


def main():
    api = config.new_client_from_config(config_file=str(ROOT / "data/k3s-kubeconfig"))
    core = client.CoreV1Api(api)
    apps = client.AppsV1Api(api)
    try:
        apps.read_namespaced_deployment("nexora-backend", "nexora", _request_timeout=8)
    except client.exceptions.ApiException as exc:
        if exc.status != 404:
            raise
    else:
        raise RuntimeError(
            "Workspace is already migrated. Refusing to overwrite its database; update the Deployment image instead."
        )
    images = json.loads((ROOT / "data/kubernetes-images.json").read_text())
    cfg = settings()
    token = cfg.github_token
    if not token and cfg.github_auth_mode == "cli":
        token = subprocess.run(
            ["gh", "auth", "token"], capture_output=True, text=True, check=True, timeout=10
        ).stdout.strip()
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "nexora-settings"},
        "type": "Opaque",
        "stringData": {
            "ADMIN_TOKEN": cfg.admin_token,
            "ACCESS_USERS_JSON": cfg.access_users_json,
            "GITHUB_TOKEN": token,
        },
    }
    upsert(core, "secret", "nexora-settings", secret)
    values = {
        "DATABASE_URL": "sqlite:////app/data/nexora.db",
        "GITHUB_AUTH_MODE": "token",
        "GITHUB_REPOSITORY": cfg.github_repository,
        # Default AI runtime: the Mac's Ollama (GPU) through Lima's host alias, which
        # forwards to the Mac's loopback only. qwen2.5-coder:7b peaked at ~5.2 GB and
        # ran at ~19 tokens/s there. For the in-cluster Ollama (kubernetes/platform/
        # ollama.yaml) use http://ollama:11434, qwen2.5-coder:3b, 8192/4096 and 4 threads.
        "OLLAMA_URL": "http://host.lima.internal:11434",
        "OLLAMA_MODEL": "qwen2.5-coder:7b",
        "OLLAMA_NUM_CTX": "16384",
        "OLLAMA_NUM_PREDICT": "8192",
        "OLLAMA_KEEP_ALIVE": "60s",
        # Lets the validation runner stop its own server (kubernetes/platform/apparmor).
        "VALIDATION_APPARMOR_PROFILE": "nexora-workload",
        "GENERATION_MODE": "llm",
        "KUBE_NAMESPACE": "nexora",
        "PROMETHEUS_URL": "http://nexora-monitoring-kube-pro-prometheus.monitoring.svc:9090",
        "GRAFANA_URL": "http://127.0.0.1:13000/d/nexora/nexora-ai",
        "CHROMA_PATH": "/app/data/chroma",
        "HF_HOME": "/app/data/huggingface",
        "VALIDATION_NAMESPACE": "nexora-validation",
        "VALIDATION_IMAGE": images["validation"],
    }
    upsert(
        core,
        "config_map",
        "nexora-settings",
        {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "nexora-settings"}, "data": values},
    )
    backup = ROOT / "data/backups/before-kubernetes-migration.sqlite"
    with sqlite3.connect(cfg.database_url.removeprefix("sqlite:///")) as source, sqlite3.connect(backup) as target:
        source.backup(target)
    subprocess.run(
        [
            "kubectl",
            "--kubeconfig=" + str(ROOT / "data/k3s-kubeconfig"),
            "exec",
            "-i",
            "-n",
            "nexora",
            "seed-data",
            "--",
            "sh",
            "-c",
            "cat > /data/nexora.db && chown 10001:10001 /data/nexora.db",
        ],
        input=backup.read_bytes(),
        check=True,
        timeout=30,
    )
    manifest = (ROOT / "kubernetes/platform/platform.yaml").read_text().replace("PLATFORM_IMAGE", images["platform"])
    subprocess.run(
        ["kubectl", "--kubeconfig=" + str(ROOT / "data/k3s-kubeconfig"), "apply", "-f", "-"],
        input=manifest,
        text=True,
        check=True,
        timeout=30,
    )
    print(
        "Workspace snapshot migrated; Kubernetes backend/frontend and direct metrics scraping configured. Credential values were not printed."
    )


if __name__ == "__main__":
    main()
