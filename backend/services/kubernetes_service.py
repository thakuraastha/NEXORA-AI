import re
from fastapi import HTTPException
from backend.core.config import settings


def valid_name(name):
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", name):
        raise ValueError("Invalid Kubernetes resource name")
    return name


def healthy(data):
    status = data.get("status", {})
    desired = data.get("spec", {}).get("replicas", 1)
    return (
        desired > 0
        and status.get("observedGeneration", 0) >= data["metadata"].get("generation", 1)
        and all(
            status.get(k, 0) == desired for k in ["replicas", "updatedReplicas", "readyReplicas", "availableReplicas"]
        )
        and status.get("terminatingReplicas", 0) == 0
        and status.get("unavailableReplicas", 0) == 0
    )


class KubernetesService:
    def __init__(self, write=False):
        from kubernetes import client, config

        cfg = settings()
        if write and not cfg.kube_write_config:
            raise HTTPException(503, "KUBE_WRITE_CONFIG is required for authorized mutations")
        try:
            path = cfg.kube_write_config if write else (cfg.kube_read_config or cfg.kubeconfig)
            if not path:
                raise HTTPException(503, "Set an explicit read-only KUBE_READ_CONFIG for dashboard queries")
            api_client = config.new_client_from_config(config_file=path or None)
            self.apps = client.AppsV1Api(api_client)
            self.core = client.CoreV1Api(api_client)
            self.coordination = client.CoordinationV1Api(api_client)
            self.api_client = api_client
            self.namespace = cfg.kube_namespace
        except Exception as exc:
            raise HTTPException(503, "Kubernetes configuration unavailable") from exc

    def raw(self, name):
        return self.api_client.sanitize_for_serialization(
            self.apps.read_namespaced_deployment(valid_name(name), self.namespace, _request_timeout=10)
        )

    @staticmethod
    def summarize(data):
        return {
            "name": data["metadata"]["name"],
            "namespace": data["metadata"]["namespace"],
            "desired_replicas": data["spec"].get("replicas", 1),
            "ready_replicas": data.get("status", {}).get("readyReplicas", 0),
            "images": [c["image"] for c in data["spec"]["template"]["spec"]["containers"]],
            "revision": data["metadata"].get("annotations", {}).get("deployment.kubernetes.io/revision", ""),
            "conditions": data.get("status", {}).get("conditions", []),
            "status": "healthy" if healthy(data) else "not_ready",
        }

    def deployments(self):
        data = self.api_client.sanitize_for_serialization(
            self.apps.list_namespaced_deployment(self.namespace, _request_timeout=10)
        )
        return [self.summarize(item) for item in data["items"]]

    def pods(self, name):
        dep = self.raw(name)
        selector = ",".join(f"{k}={v}" for k, v in dep["spec"]["selector"]["matchLabels"].items())
        data = self.api_client.sanitize_for_serialization(
            self.core.list_namespaced_pod(self.namespace, label_selector=selector, _request_timeout=10)
        )
        return [
            {
                "name": p["metadata"]["name"],
                "phase": p.get("status", {}).get("phase"),
                "containers": p.get("status", {}).get("containerStatuses", []),
                "images": [c["image"] for c in p["spec"]["containers"]],
            }
            for p in data["items"]
        ]

    def patch(self, name, body):
        operations = []
        if "metadata" in body:
            current = self.raw(name)
            annotations = {**current["metadata"].get("annotations", {}), **body["metadata"].get("annotations", {})}
            operations.append({"op": "add", "path": "/metadata/annotations", "value": annotations})
        if "spec" in body and "template" in body["spec"]:
            operations.append({"op": "replace", "path": "/spec/template", "value": body["spec"]["template"]})
        # Passing an operation list selects JSON Patch in the official SDK.
        self.apps.patch_namespaced_deployment(
            valid_name(name),
            self.namespace,
            operations,
            _content_type="application/json-patch+json",
            _request_timeout=15,
        )

    def acquire(self, name):
        from kubernetes.client.exceptions import ApiException

        valid_name(name)
        try:
            self.coordination.create_namespaced_lease(
                self.namespace,
                {
                    "apiVersion": "coordination.k8s.io/v1",
                    "kind": "Lease",
                    "metadata": {"name": "nexora-operation-lock"},
                    "spec": {"holderIdentity": name},
                },
                _request_timeout=10,
            )
        except ApiException as exc:
            if exc.status == 409:
                raise HTTPException(409, "Another deployment operation holds the cluster lock") from exc
            raise

    def release(self):
        self.coordination.delete_namespaced_lease("nexora-operation-lock", self.namespace, _request_timeout=10)
