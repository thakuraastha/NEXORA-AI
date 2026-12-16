"""An in-memory stand-in for the parts of the Kubernetes API the release path uses, with the API server's
concurrency semantics: JSON Patch (add/replace/test, a failed test is HTTP 422 and changes nothing), a
resourceVersion bumped on every write, metadata.generation bumped on every spec change, and Leases with
create (409 AlreadyExists), replace conditioned on resourceVersion (409 Conflict) and delete with uid /
resourceVersion preconditions. Several KubernetesService controllers can share one FakeApiServer, each with its
own installation directory, so lock contention, lease takeover and fencing run through the production code.
"""
import copy
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from kubernetes.client.exceptions import ApiException

from backend.services.kubernetes_service import KubernetesService

NAME = "nexora-app"


def base_deployment(image="old:healthy"):
    return {
        "metadata": {"name": NAME, "namespace": "nexora", "generation": 3, "resourceVersion": "100", "uid": "dep-uid",
                     "annotations": {"deployment.kubernetes.io/revision": "3"}},
        "spec": {"replicas": 1, "selector": {"matchLabels": {"app": NAME}},
                 "template": {"metadata": {"labels": {"app": NAME}},
                              "spec": {"containers": [{"name": "app", "image": image}]}}},
        "status": {"observedGeneration": 3, "replicas": 1, "updatedReplicas": 1, "readyReplicas": 1,
                   "availableReplicas": 1},
    }


def _segments(path):
    return [p.replace("~1", "/").replace("~0", "~") for p in path.split("/")[1:]]


def apply_json_patch(document, operations):
    """RFC 6902 subset (add, replace, test) as the API server applies it: all or nothing."""
    doc = copy.deepcopy(document)
    for op in operations:
        *parents, key = _segments(op["path"])
        target = doc
        for part in parents:
            if not isinstance(target, dict) or part not in target:
                raise ApiException(status=422, reason=f"path {op['path']} not found")
            target = target[part]
        if op["op"] == "test":
            if not isinstance(target, dict) or target.get(key, object()) != op["value"]:
                raise ApiException(status=422, reason=f"testing value {op['path']} failed")
        elif op["op"] == "add":
            target[key] = copy.deepcopy(op["value"])
        elif op["op"] == "replace":
            if key not in target:
                raise ApiException(status=422, reason=f"replace of missing {op['path']}")
            target[key] = copy.deepcopy(op["value"])
        else:
            raise ApiException(status=422, reason=f"unsupported op {op['op']}")
    return doc


def _stamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value


class FakeApiServer:
    def __init__(self, image="old:healthy"):
        self.mutex = threading.RLock()
        self.deployment = base_deployment(image)
        self.lease = None
        self.uids = 0
        self.writes = []  # (holder token at write time, operations) of every accepted Deployment patch
        self.on_patch = None  # hook(server, operations) called before a Deployment patch is evaluated

    # ---------------------------------------------------------------- Deployment
    def _bump(self, before, after):
        after["metadata"]["resourceVersion"] = str(int(before["metadata"]["resourceVersion"]) + 1)
        if before["spec"] != after["spec"]:
            after["metadata"]["generation"] = before["metadata"]["generation"] + 1
            revision = int(before["metadata"]["annotations"].get("deployment.kubernetes.io/revision", "0")) + 1
            after["metadata"].setdefault("annotations", {})["deployment.kubernetes.io/revision"] = str(revision)
        return after

    def read_namespaced_deployment(self, name, namespace, **kwargs):
        with self.mutex:
            return copy.deepcopy(self.deployment)

    def patch_namespaced_deployment(self, name, namespace, operations, **kwargs):
        if self.on_patch:
            hook, self.on_patch = self.on_patch, None
            hook(self, operations)
        with self.mutex:
            after = self._bump(self.deployment, apply_json_patch(self.deployment, operations))
            self.deployment = after
            self.writes.append(copy.deepcopy(operations))
            return copy.deepcopy(after)

    def operator_change(self, image):
        """Someone outside NEXORA (kubectl set image) changes the Deployment: a new generation, no fence."""
        with self.mutex:
            after = copy.deepcopy(self.deployment)
            after["spec"]["template"]["spec"]["containers"][0]["image"] = image
            self.deployment = self._bump(self.deployment, after)

    def converge(self):
        """The Deployment controller finishes the rollout of whatever template is current."""
        with self.mutex:
            status = self.deployment["status"]
            status["observedGeneration"] = self.deployment["metadata"]["generation"]

    def image(self):
        return self.deployment["spec"]["template"]["spec"]["containers"][0]["image"]

    # ---------------------------------------------------------------- Lease
    def _lease_from(self, body, uid, version):
        spec = body["spec"]
        return SimpleNamespace(
            spec=SimpleNamespace(holder_identity=spec["holderIdentity"], lease_duration_seconds=spec["leaseDurationSeconds"],
                                 acquire_time=_stamp(spec.get("acquireTime")), renew_time=_stamp(spec.get("renewTime"))),
            metadata=SimpleNamespace(uid=uid, resource_version=str(version), creation_timestamp=_stamp(spec.get("acquireTime"))))

    def create_namespaced_lease(self, namespace, body, **kwargs):
        with self.mutex:
            if self.lease is not None:
                raise ApiException(status=409, reason="AlreadyExists")
            self.uids += 1
            self.lease = self._lease_from(body, f"lease-{self.uids}", 1)
            return copy.deepcopy(self.lease)

    def read_namespaced_lease(self, name, namespace, **kwargs):
        with self.mutex:
            if self.lease is None:
                raise ApiException(status=404, reason="NotFound")
            return copy.deepcopy(self.lease)

    def replace_namespaced_lease(self, name, namespace, body, **kwargs):
        with self.mutex:
            if self.lease is None:
                raise ApiException(status=404, reason="NotFound")
            if body["metadata"].get("resourceVersion") != self.lease.metadata.resource_version:
                raise ApiException(status=409, reason="Conflict")
            self.lease = self._lease_from(body, self.lease.metadata.uid, int(self.lease.metadata.resource_version) + 1)
            return copy.deepcopy(self.lease)

    def delete_namespaced_lease(self, name, namespace, body=None, **kwargs):
        with self.mutex:
            if self.lease is None:
                raise ApiException(status=404, reason="NotFound")
            pre = (body or {}).get("preconditions") or {}
            if pre.get("uid") not in (None, self.lease.metadata.uid) or \
                    pre.get("resourceVersion") not in (None, self.lease.metadata.resource_version):
                raise ApiException(status=409, reason="Conflict")
            self.lease = None

    def age_lease(self, seconds):
        """Time passes for the Lease (its holder stalled): renew/acquire stamps move `seconds` into the past."""
        with self.mutex:
            for field in ("renew_time", "acquire_time"):
                setattr(self.lease.spec, field, getattr(self.lease.spec, field) - timedelta(seconds=seconds))


class _Serializer:
    @staticmethod
    def sanitize_for_serialization(value):
        return copy.deepcopy(value)


def controller(server, root, label, environment="production"):
    """A KubernetesService wired to `server`, with its own installation directory (own local lock and id)."""
    service = object.__new__(KubernetesService)
    service.namespace, service.environment, service.lock_namespace = "nexora", environment, "nexora"
    service.apps = service.coordination = server
    service.api_client = _Serializer()
    service.operation_root = root / label
    service.rollout_timeout = 120
    return service


def now():
    return datetime.now(timezone.utc)
