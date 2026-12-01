"""Initialize an empty cluster's trusted baseline; never approve a generated release.

Usage: bootstrap_release_target.py <image@sha256:...> [staging|production]  (default production)."""

import copy
import json
import sys
import yaml
from kubernetes import client, config
from backend.core.config import ROOT
from backend.services.environments import PRODUCTION, environment


def manifests(image, name=PRODUCTION):
    """The release target Deployment and Service for one environment, with its configured values."""
    target = environment(name)
    deployment = yaml.safe_load((ROOT / "kubernetes/deployment.yaml").read_text())
    deployment["metadata"]["namespace"] = target.namespace
    deployment["metadata"]["annotations"] = {"nexora.ai/bootstrap": "trusted-starter-not-a-generated-release"}
    deployment["spec"]["replicas"] = target.replicas
    pod = deployment["spec"]["template"]["spec"]
    pod["imagePullSecrets"] = [{"name": "ghcr-pull"}]
    pod["containers"][0]["image"] = image
    pod["containers"][0]["resources"] = copy.deepcopy(target.resources)
    pod["containers"][0]["command"] = ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
    service = yaml.safe_load((ROOT / "kubernetes/service.yaml").read_text())
    service["metadata"]["namespace"] = target.namespace
    return deployment, service


def main(image, name=PRODUCTION):
    if "@sha256:" not in image:
        raise ValueError("An immutable locally imported bootstrap digest is required")
    deployment, service = manifests(image, name)
    namespace = deployment["metadata"]["namespace"]
    api = config.new_client_from_config(config_file=str(ROOT / "data/k3s-kubeconfig"))
    apps = client.AppsV1Api(api)
    core = client.CoreV1Api(api)
    try:
        apps.read_namespaced_deployment("nexora-app", namespace, _request_timeout=10)
    except client.exceptions.ApiException as exc:
        if exc.status != 404:
            raise
    else:
        raise ValueError("Release target already exists; refusing to overwrite it")
    apps.create_namespaced_deployment(namespace, deployment, _request_timeout=15)
    try:
        core.create_namespaced_service(namespace, service, _request_timeout=15)
    except client.exceptions.ApiException as exc:
        if exc.status != 409:
            raise
    print(json.dumps({"target": "nexora-app", "environment": name, "status": "bootstrap-created",
                      "generated_release_approved": False}))


if __name__ == "__main__":
    main(*sys.argv[1:3])
