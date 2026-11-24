"""Initialize an empty cluster's trusted baseline; never approve a generated release."""

import json
import sys
import yaml
from kubernetes import client, config
from backend.core.config import ROOT


def main(image):
    if "@sha256:" not in image:
        raise ValueError("An immutable locally imported bootstrap digest is required")
    api = config.new_client_from_config(config_file=str(ROOT / "data/k3s-kubeconfig"))
    apps = client.AppsV1Api(api)
    core = client.CoreV1Api(api)
    try:
        apps.read_namespaced_deployment("nexora-app", "nexora", _request_timeout=10)
    except client.exceptions.ApiException as exc:
        if exc.status != 404:
            raise
    else:
        raise ValueError("Release target already exists; refusing to overwrite it")
    deployment = yaml.safe_load((ROOT / "kubernetes/deployment.yaml").read_text())
    deployment["metadata"]["annotations"] = {"nexora.ai/bootstrap": "trusted-starter-not-a-generated-release"}
    deployment["spec"]["replicas"] = 2
    pod = deployment["spec"]["template"]["spec"]
    pod["imagePullSecrets"] = [{"name": "ghcr-pull"}]
    pod["containers"][0]["image"] = image
    pod["containers"][0]["command"] = ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
    apps.create_namespaced_deployment("nexora", deployment, _request_timeout=15)
    service = yaml.safe_load((ROOT / "kubernetes/service.yaml").read_text())
    try:
        core.create_namespaced_service("nexora", service, _request_timeout=15)
    except client.exceptions.ApiException as exc:
        if exc.status != 409:
            raise
    print(json.dumps({"target": "nexora-app", "status": "bootstrap-created", "generated_release_approved": False}))


if __name__ == "__main__":
    main(sys.argv[1])
