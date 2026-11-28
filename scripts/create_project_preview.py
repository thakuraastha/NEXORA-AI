"""Create an isolated exact-source Kubernetes preview only after Kubernetes validation."""

import base64
import gzip
import json
import sys
from kubernetes import client, config
from backend.core.config import ROOT
from backend.core.database import SessionLocal
from backend.api.projects import fetch
from backend.api.workflow import require_runtime
from backend.core.security import content_hash
from backend.services.artifact_validation import INIT


def run(project_id):
    if __import__("os").getenv("KUBERNETES_SERVICE_HOST"):
        config.load_incluster_config()
        api = client.ApiClient()
    else:
        api = config.new_client_from_config(config_file=str(ROOT / "data/k3s-kubeconfig"))
    core = client.CoreV1Api(api)
    apps = client.AppsV1Api(api)
    custom = client.CustomObjectsApi(api)
    if __import__("os").getenv("KUBERNETES_SERVICE_HOST"):
        with SessionLocal() as db:
            p = fetch(db, project_id)
            require_runtime(db, p)
            if p.approved_hash != content_hash(p.files):
                raise ValueError("Exact source is not approved")
            files, version = dict(p.files), content_hash(p.files)
    else:
        import httpx
        from backend.core.config import settings

        response = httpx.get(
            f"http://127.0.0.1:18000/api/projects/{project_id}/review",
            headers={"Authorization": "Bearer " + settings().admin_token},
            timeout=30,
        )
        response.raise_for_status()
        record = response.json()
        current = record["project"]
        runtime = next((check["result"] for check in record["checks"] if check["kind"] == "runtime"), {})
        if not current["approved"] or runtime.get("status") != "passed" or runtime.get("executor") != "kubernetes":
            raise ValueError("Current approved source requires passing Kubernetes runtime evidence")
        files, version = current["files"], current["content_hash"]
    image = __import__("backend.core.config", fromlist=["settings"]).settings().validation_image
    if not image:
        image = json.loads((ROOT / "data/kubernetes-images.json").read_text())["validation"]
    name = f"project-{project_id}-preview"
    ns = "nexora"
    cm = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": name},
        "binaryData": {"source.gz": base64.b64encode(gzip.compress(json.dumps(files).encode())).decode()},
    }
    try:
        core.create_namespaced_config_map(ns, cm)
    except client.exceptions.ApiException as exc:
        if exc.status != 409:
            raise
        core.replace_namespaced_config_map(name, ns, cm)
    restricted = {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}}
    pod = {
        "automountServiceAccountToken": False,
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": 65534,
            "runAsGroup": 65534,
            "fsGroup": 65534,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "initContainers": [
            {
                "name": "source",
                "image": image,
                "command": ["python", "-c", INIT],
                "securityContext": restricted,
                "volumeMounts": [
                    {"name": "input", "mountPath": "/input", "readOnly": True},
                    {"name": "source", "mountPath": "/workspace"},
                ],
            }
        ],
        "containers": [
            {
                "name": "app",
                "image": image,
                "command": ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"],
                "workingDir": "/workspace",
                "env": [{"name": "PYTHONDONTWRITEBYTECODE", "value": "1"}],
                "ports": [{"name": "http", "containerPort": 8000}],
                "securityContext": restricted,
                "resources": {
                    "requests": {"cpu": "50m", "memory": "64Mi"},
                    "limits": {"cpu": "500m", "memory": "256Mi"},
                },
                "startupProbe": {
                    "httpGet": {"path": "/health", "port": "http"},
                    "periodSeconds": 2,
                    "failureThreshold": 30,
                },
                "readinessProbe": {"httpGet": {"path": "/health", "port": "http"}, "periodSeconds": 3},
                "livenessProbe": {"httpGet": {"path": "/health", "port": "http"}, "periodSeconds": 15},
                "volumeMounts": [
                    {"name": "source", "mountPath": "/workspace", "readOnly": True},
                    {"name": "tmp", "mountPath": "/tmp"},
                ],
            }
        ],
        "volumes": [
            {"name": "input", "configMap": {"name": name}},
            {"name": "source", "emptyDir": {"sizeLimit": "16Mi"}},
            {"name": "tmp", "emptyDir": {"sizeLimit": "32Mi"}},
        ],
    }
    dep = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": name, "annotations": {"nexora.ai/source-hash": version}},
        "spec": {
            # Generated starters keep state in process memory; more replicas would split it.
            "replicas": 1,
            "selector": {"matchLabels": {"app": name}},
            "template": {"metadata": {"labels": {"app": name, "nexora.ai/generated": "true"}}, "spec": pod},
        },
    }
    try:
        apps.create_namespaced_deployment(ns, dep)
    except client.exceptions.ApiException as exc:
        if exc.status != 409:
            raise
        apps.replace_namespaced_deployment(name, ns, dep)
    svc = {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": name, "labels": {"app": name}},
        "spec": {"selector": {"app": name}, "ports": [{"name": "http", "port": 8000, "targetPort": "http"}]},
    }
    try:
        core.create_namespaced_service(ns, svc)
    except client.exceptions.ApiException as exc:
        if exc.status != 409:
            raise
    monitor = {
        "apiVersion": "monitoring.coreos.com/v1",
        "kind": "ServiceMonitor",
        "metadata": {"name": name, "labels": {"release": "nexora-monitoring"}},
        "spec": {
            "selector": {"matchLabels": {"app": name}},
            "endpoints": [{"port": "http", "path": "/metrics", "interval": "15s"}],
        },
    }
    try:
        custom.create_namespaced_custom_object("monitoring.coreos.com", "v1", ns, "servicemonitors", monitor)
    except client.exceptions.ApiException as exc:
        if exc.status != 409:
            raise
    print(
        json.dumps(
            {
                "project_id": project_id,
                "deployment": name,
                "source_hash": version,
                "runner_image": image,
                "stage": "Kubernetes preview; not a merged CI release",
            }
        )
    )


if __name__ == "__main__":
    run(int(sys.argv[1]))
