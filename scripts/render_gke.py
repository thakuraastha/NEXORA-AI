"""Render private GKE manifests; never creates cloud resources or copies credentials."""

import argparse
from pathlib import Path
import re

import yaml

ROOT = Path(__file__).resolve().parents[1]


def pinned_image(value):
    if not re.fullmatch(r"[a-z0-9.-]+/[A-Za-z0-9_./-]+@sha256:[a-f0-9]{64}", value):
        raise argparse.ArgumentTypeError("Use a registry image pinned to its sha256 digest")
    if value.startswith(("localhost/", "127.0.0.1/")):
        raise argparse.ArgumentTypeError("The cloud cluster cannot pull Mac-local images")
    return value


def render(platform_image, validation_image, grafana_url):
    # Monitoring CRDs must exist before the ServiceMonitor can be applied.
    paths = ["namespace.yaml", "rbac.yaml", "platform/model-power.yaml",
             "platform/github-connections.yaml", "platform/validation.yaml",
             "platform/platform.yaml", "platform/ollama.yaml"]
    documents = []
    for path in paths:
        documents.extend(d for d in yaml.safe_load_all((ROOT / "kubernetes" / path).read_text())
                         if d and d["kind"] != "Secret")
    for item in documents:
        if item["kind"] == "PersistentVolumeClaim":
            item["spec"]["storageClassName"] = "standard-rwo"
        if item["kind"] != "Deployment":
            continue
        pod = item["spec"]["template"]["spec"]
        # The Lima-only Localhost profile is not installed on GKE nodes.
        pod.setdefault("securityContext", {})["appArmorProfile"] = {"type": "RuntimeDefault"}
        for container in pod["containers"]:
            if container["image"] == "PLATFORM_IMAGE":
                container["image"] = platform_image
        if item["metadata"]["name"] == "ollama":
            # A paused model is intentional until capacity and costs are approved.
            item["spec"]["replicas"] = 0
    documents.append({
        "apiVersion": "v1", "kind": "ConfigMap",
        "metadata": {"name": "nexora-settings", "namespace": "nexora"},
        "data": {
            "DATABASE_URL": "sqlite:////app/data/nexora.db",
            "GITHUB_AUTH_MODE": "token", "OLLAMA_URL": "http://ollama:11434",
            "OLLAMA_MODEL": "qwen2.5-coder:3b", "OLLAMA_NUM_CTX": "8192",
            "OLLAMA_NUM_PREDICT": "4096", "OLLAMA_NUM_THREAD": "4",
            "OLLAMA_KEEP_ALIVE": "60s", "GENERATION_MODE": "llm",
            "VALIDATION_APPARMOR_PROFILE": "", "VALIDATION_IMAGE": validation_image,
            "VALIDATION_NAMESPACE": "nexora-validation", "KUBE_NAMESPACE": "nexora",
            "CHROMA_PATH": "/app/data/chroma", "HF_HOME": "/app/data/huggingface",
            "PROMETHEUS_URL": "http://nexora-monitoring-kube-pro-prometheus.monitoring.svc:9090",
            "GRAFANA_URL": grafana_url,
        },
    })
    return documents


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform-image", required=True, type=pinned_image)
    parser.add_argument("--validation-image", required=True, type=pinned_image)
    parser.add_argument("--grafana-url", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if not args.grafana_url.startswith("https://"):
        parser.error("Use the authenticated HTTPS dashboard URL")
    if args.output.exists():
        parser.error("Output already exists; use a new path to preserve the reviewed bundle")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(yaml.safe_dump_all(render(
        args.platform_image, args.validation_image, args.grafana_url,
    ), sort_keys=False))
    print("Private manifests rendered. No resources created and no credentials copied.")


if __name__ == "__main__":
    main()
