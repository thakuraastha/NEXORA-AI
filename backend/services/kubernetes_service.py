import re
from fastapi import HTTPException
from backend.core.config import settings
from backend.core.telemetry import operation


LEASE_NAME = "nexora-operation-lock"
ARGOCD_NAMESPACE = "argocd"  # where Argo CD keeps Applications; nexora-gitops-reader grants list there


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


def progress_deadline_exceeded(deployment, since=None):
    """True when the Deployment's Progressing condition says its CURRENT rollout exceeded its deadline.

    A condition left over from an earlier rollout does not count. After a failed rollout is restored, Kubernetes
    can keep ProgressDeadlineExceeded while the failed pod is still terminating; reading it as a new failure
    wrongly fails the restore, or rejects the next (healthy) release outright. So the condition counts only when
    the controller has observed the current spec and, when `since` (a UTC datetime) is given, when it was last
    updated at or after `since`, i.e. during the wait that is reading it."""
    import datetime as _dt

    meta, status = deployment.get("metadata") or {}, deployment.get("status") or {}
    if status.get("observedGeneration", 0) < meta.get("generation", 1):
        return False
    for condition in status.get("conditions") or []:
        if condition.get("type") != "Progressing" or condition.get("reason") != "ProgressDeadlineExceeded":
            continue
        if since is None:
            return True
        stamp = condition.get("lastUpdateTime") or condition.get("lastTransitionTime")
        if isinstance(stamp, str):
            try:
                stamp = _dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            except ValueError:
                return True  # unreadable time: keep the old behaviour rather than ignore a stall
        if stamp is None:
            return True
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=_dt.timezone.utc)
        if stamp >= since - _dt.timedelta(seconds=1):
            return True
    return False


class KubernetesService:
    def __init__(self, write=False, environment="production"):
        from kubernetes import client, config
        from backend.services.environments import environment as release_environment

        cfg = settings()
        target = release_environment(environment)
        import os

        in_cluster = bool(os.getenv("KUBERNETES_SERVICE_HOST"))
        if write and not cfg.kube_write_config and not in_cluster:
            raise HTTPException(503, "KUBE_WRITE_CONFIG is required for authorized mutations")
        try:
            path = cfg.kube_write_config if write else (cfg.kube_read_config or cfg.kubeconfig)
            if in_cluster:
                config.load_incluster_config()
                api_client = client.ApiClient()
            elif not path:
                raise HTTPException(503, "Set an explicit read-only KUBE_READ_CONFIG for dashboard queries")
            else:
                api_client = config.new_client_from_config(config_file=path)
            self.apps = client.AppsV1Api(api_client)
            self.core = client.CoreV1Api(api_client)
            self.coordination = client.CoordinationV1Api(api_client)
            self.api_client = api_client
            from backend.core.telemetry import request_id, traceparent
            import uuid

            trace = request_id.get() or uuid.uuid4().hex
            api_client.set_default_header("X-Request-ID", trace)
            api_client.set_default_header("traceparent", traceparent(trace))
            # The release target namespace follows the environment; the single operation lock stays in
            # the platform namespace so staging and production releases never run concurrently.
            self.environment = target.name
            self.namespace = target.namespace
            self.lock_namespace = cfg.kube_namespace
        except Exception as exc:
            raise HTTPException(503, "Kubernetes configuration unavailable") from exc

    @operation("kubernetes.read")
    def raw(self, name):
        return self.api_client.sanitize_for_serialization(
            self.apps.read_namespaced_deployment(valid_name(name), self.namespace, _request_timeout=10)
        )

    @property
    def lease_namespace(self):
        return getattr(self, "lock_namespace", None) or self.namespace

    @staticmethod
    def summarize(data):
        from backend.services.environments import for_namespace

        return {
            "name": data["metadata"]["name"],
            "namespace": data["metadata"]["namespace"],
            "environment": for_namespace(data["metadata"]["namespace"]),
            "desired_replicas": data["spec"].get("replicas", 1),
            "ready_replicas": data.get("status", {}).get("readyReplicas", 0),
            "images": [c["image"] for c in data["spec"]["template"]["spec"]["containers"]],
            "revision": (data["metadata"].get("annotations") or {}).get("deployment.kubernetes.io/revision", ""),
            "conditions": data.get("status", {}).get("conditions", []),
            "status": "paused" if data["spec"].get("replicas", 1) == 0 else "healthy" if healthy(data) else "not_ready",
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

    @operation("kubernetes.patch")
    def patch(self, name, body, fence=None):
        """JSON-patch the Deployment. With `fence` ({"generation": G or None}) this is a fenced write: the
        Lease is renewed first (raising FencedOut if this operation lost it) and the patch starts with `test`
        operations on this operation's fence token and holder, and on generation G when given, which the API
        server evaluates atomically with the change. A refused test raises FencedOut or Superseded."""
        from backend.services import fencing

        operations = []
        if "metadata" in body:
            current = self.raw(name)
            additions = body["metadata"].get("annotations") or {}
            if current["metadata"].get("annotations"):
                # One operation per key: never rewrite annotations another writer added since the read.
                operations += [{"op": "add", "path": fencing.annotation_path(k), "value": v} for k, v in additions.items()]
            else:
                operations.append({"op": "add", "path": "/metadata/annotations", "value": dict(additions)})
        if "spec" in body and "template" in body["spec"]:
            operations.append({"op": "replace", "path": "/spec/template", "value": body["spec"]["template"]})
        if "strategy" in body.get("spec", {}):
            operations.append({"op": "add", "path": "/spec/strategy", "value": body["spec"]["strategy"]})
        if "replicas" in body.get("spec", {}):
            operations.append({"op": "replace", "path": "/spec/replicas", "value": body["spec"]["replicas"]})
        if fence is not None:
            self.renew()
            operations = fencing.guard_operations(self.fence_token, self.holder, fence.get("generation")) + operations
        return self._json_patch(name, operations, fence)

    def _json_patch(self, name, operations, fence=None):
        from kubernetes.client.exceptions import ApiException
        from backend.services import fencing

        try:
            # Passing an operation list selects JSON Patch in the official SDK.
            written = self.apps.patch_namespaced_deployment(
                valid_name(name),
                self.namespace,
                operations,
                _content_type="application/json-patch+json",
                _request_timeout=15,
            )
        except ApiException as exc:
            # 422: a `test` operation failed; 409: a conflicting write. Judge which from a fresh read.
            if fence is None or exc.status not in {409, 422}:
                raise
            try:
                current = self.raw(name)
            except Exception:
                current = None
            reason = fencing.refused(current, self.fence_token, self.holder, fence.get("generation"))
            if reason is None:
                raise
            raise reason from exc
        return self.api_client.sanitize_for_serialization(written) if written is not None else None

    def claim_fence(self, name, attempts=5):
        """Stamp the next fence token on Deployment `name` for this operation (requires the Lease). The claim is
        conditioned on the resourceVersion that was read, so two claimants can never both succeed."""
        from kubernetes.client.exceptions import ApiException
        from backend.services import fencing

        self.renew()
        for _ in range(attempts):
            current = self.raw(name)
            token = fencing.token_of(current) + 1
            try:
                self._json_patch(name, fencing.claim_operations(current, token, self.holder))
            except ApiException as exc:
                if exc.status in {409, 422}:  # written since the read (often a status update): read again
                    continue
                raise
            self.fence_token = token
            return token
        raise fencing.FencedOut(f"could not claim a fence token on {name}: it kept changing")

    def renew(self):
        """Prove and extend ownership of the Lease. The replace is conditioned on the resourceVersion just read,
        so it cannot overwrite a takeover; a Lease that is gone, has another uid or holder, or has already
        expired means this operation lost the lock (FencedOut)."""
        import time
        from kubernetes.client.exceptions import ApiException
        from backend.services import fencing

        try:
            current = self.coordination.read_namespaced_lease(LEASE_NAME, self.lease_namespace, _request_timeout=10)
        except ApiException as exc:
            if exc.status == 404:
                raise fencing.FencedOut("the operation Lease no longer exists") from exc
            raise
        if current.metadata.uid != self.lease.metadata.uid or current.spec.holder_identity != self.holder:
            raise fencing.FencedOut(f"the operation Lease is held by {current.spec.holder_identity or 'unknown holder'}")
        if self.lease_expired(current):
            raise fencing.FencedOut("the operation Lease expired before it was renewed")
        body = self._lease_body(None, renewed_only=True)
        body["metadata"]["resourceVersion"] = current.metadata.resource_version
        try:
            self.lease = self.coordination.replace_namespaced_lease(LEASE_NAME, self.lease_namespace, body,
                                                                    _request_timeout=10)
        except ApiException as exc:
            if exc.status in {404, 409}:
                raise fencing.FencedOut("the operation Lease changed while it was being renewed") from exc
            raise
        self.renewed_at = time.monotonic()
        return self.lease

    def keep_alive(self):
        """Renew the Lease when a third of its duration has passed since the last renewal (long verifications)."""
        import time

        # None means "never renewed". Not 0: time.monotonic() counts from boot, so on a machine that booted
        # minutes ago (a fresh CI worker) "now - 0" is below the threshold and a due renewal would be skipped.
        if getattr(self, "lease", None) is None:
            return  # no operation Lease is held (before acquire or after release): nothing to keep alive
        last = getattr(self, "renewed_at", None)
        if last is None or time.monotonic() - last >= self.lease_seconds() / 3:
            self.renew()

    def acquire(self, name):
        from kubernetes.client.exceptions import ApiException

        valid_name(name)
        import fcntl
        import uuid
        from backend.core.config import ROOT

        lock_root = getattr(self, "operation_root", ROOT / "data")
        lock_root.mkdir(parents=True, exist_ok=True)
        self.local_lock = (lock_root / "cluster-operation.lock").open("a")
        try:
            fcntl.flock(self.local_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self.local_lock.close()
            raise HTTPException(409, "Another local cluster operation is running") from exc
        installation = lock_root / "controller-id"
        if not installation.exists():
            installation.write_text(uuid.uuid4().hex)
        self.controller_id = installation.read_text().strip()
        # Unique per operation: a later operation of this installation never passes for this one.
        self.lease_name_suffix = uuid.uuid4().hex[:12] + ":" + name
        self.holder = self.controller_id + ":" + self.lease_name_suffix
        self.fence_token = None
        try:
            self.lease = self._claim_lease(name)
            import time

            self.renewed_at = time.monotonic()
        except ApiException as exc:
            self.local_lock.close()
            if exc.status == 409:
                raise HTTPException(409, "Another deployment operation holds the cluster lock") from exc
            raise
        except Exception:
            self.local_lock.close()
            raise

    def lease_seconds(self):
        # The holder renews before every write and every third of this duration while it verifies (keep_alive);
        # the duration still outlives one deploy plus its verified restoration if a renewal is late.
        timeout = getattr(self, "rollout_timeout", settings().rollout_timeout)
        return max(600, 3 * int(timeout) + 120)

    def _lease_body(self, name, renewed_only=False):
        from datetime import datetime, timezone

        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        if not renewed_only:
            self.acquired_at = stamp
        return {
            "apiVersion": "coordination.k8s.io/v1",
            "kind": "Lease",
            "metadata": {"name": LEASE_NAME},
            "spec": {
                "holderIdentity": getattr(self, "holder", None) or self.controller_id + ":" + name,
                "leaseDurationSeconds": self.lease_seconds(),
                "acquireTime": getattr(self, "acquired_at", stamp),
                "renewTime": stamp,
            },
        }

    def lease_expired(self, lease):
        from datetime import datetime, timedelta, timezone

        spec, metadata = lease.spec, lease.metadata
        started = spec.renew_time or spec.acquire_time or metadata.creation_timestamp
        if started is None:
            return False
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        # Leases written before durations were recorded fall back to the current bound.
        duration = spec.lease_duration_seconds or self.lease_seconds()
        return datetime.now(timezone.utc) > started + timedelta(seconds=duration)

    def _claim_lease(self, name):
        from kubernetes.client.exceptions import ApiException

        try:
            return self.coordination.create_namespaced_lease(self.lease_namespace, self._lease_body(name), _request_timeout=10)
        except ApiException as exc:
            if exc.status != 409:
                raise
        current = self.coordination.read_namespaced_lease(LEASE_NAME, self.lease_namespace, _request_timeout=10)
        if not self.lease_expired(current):
            raise HTTPException(
                409, f"Another deployment operation holds the cluster lock ({current.spec.holder_identity or 'unknown holder'})"
            )
        # Delete only the exact expired object: a concurrent takeover changes uid/resourceVersion.
        try:
            self.coordination.delete_namespaced_lease(
                LEASE_NAME,
                self.lease_namespace,
                body={
                    "preconditions": {
                        "uid": current.metadata.uid,
                        "resourceVersion": current.metadata.resource_version,
                    }
                },
                _request_timeout=10,
            )
        except ApiException as exc:
            if exc.status in {404, 409}:
                raise HTTPException(409, "Another operation replaced the expired cluster lock; retry") from exc
            raise
        return self.coordination.create_namespaced_lease(self.lease_namespace, self._lease_body(name), _request_timeout=10)

    def release(self):
        from kubernetes.client.exceptions import ApiException

        try:
            # The uid precondition never deletes a lease another operation now owns.
            self.coordination.delete_namespaced_lease(
                LEASE_NAME,
                self.lease_namespace,
                body={"preconditions": {"uid": self.lease.metadata.uid}},
                _request_timeout=10,
            )
        except ApiException as exc:
            if exc.status not in {404, 409}:
                raise
        finally:
            # Released: a later keep_alive must not try to renew a Lease this operation no longer holds.
            self.lease, self.renewed_at = None, None
            self.local_lock.close()

    def operation_holder(self):
        """{"holder", "live"} of the operation Lease, or None when no operation holds it (read only)."""
        from kubernetes.client.exceptions import ApiException

        try:
            lease = self.coordination.read_namespaced_lease(LEASE_NAME, self.lease_namespace, _request_timeout=10)
        except ApiException as exc:
            if exc.status == 404:
                return None
            raise
        return {"holder": lease.spec.holder_identity or "", "live": not self.lease_expired(lease)}

    @operation("kubernetes.smoke")
    def smoke(self, name):
        import json

        response = self.core.connect_get_namespaced_service_proxy_with_path(
            name + ":http", self.namespace, "health", _preload_content=False, _request_timeout=10
        )
        # Keep raw bytes: the SDK's str decoder stringifies JSON dictionaries.
        if response.status != 200:
            raise RuntimeError("Application smoke endpoint returned a non-200 status")
        payload = json.loads(response.data)
        if not isinstance(payload, dict) or payload.get("status") != "ok":
            raise RuntimeError("Application health endpoint did not confirm status=ok")
        return {"path": "/health", "status": "ok"}

    def rollout_snapshot(self, name, event_limit=30):
        """One bounded observation of a release for rollout_classifier: the Deployment, its ReplicaSets, its
        pods (status fields only) and the most recent events about them. Reading the Deployment must succeed;
        ReplicaSets and events are best effort and a failure to read them is listed under "errors"."""
        from backend.core.security import redact

        deployment = self.raw(name)
        selector = ",".join(f"{k}={v}" for k, v in deployment["spec"]["selector"]["matchLabels"].items())
        serialize = self.api_client.sanitize_for_serialization
        snapshot = {"deployment": deployment, "replica_sets": [], "pods": [], "events": [], "errors": []}
        try:
            items = serialize(self.apps.list_namespaced_replica_set(
                self.namespace, label_selector=selector, limit=50, _request_timeout=10))["items"]
            snapshot["replica_sets"] = [
                {"metadata": {"name": rs["metadata"]["name"], "labels": rs["metadata"].get("labels") or {},
                              "annotations": {k: v for k, v in (rs["metadata"].get("annotations") or {}).items()
                                              if k == "deployment.kubernetes.io/revision"}},
                 "status": rs.get("status") or {}}
                for rs in items
            ]
        except Exception as exc:
            snapshot["errors"].append(f"replicasets unavailable ({type(exc).__name__})")
        items = serialize(self.core.list_namespaced_pod(
            self.namespace, label_selector=selector, limit=50, _request_timeout=10))["items"]
        image = next((c["image"] for c in deployment["spec"]["template"]["spec"]["containers"] if c["name"] == "app"),
                     None)
        for pod in items:
            status = pod.get("status") or {}
            trimmed = {
                "metadata": {k: pod["metadata"].get(k) for k in ("name", "labels", "creationTimestamp", "deletionTimestamp")},
                "spec": {"nodeName": (pod.get("spec") or {}).get("nodeName")},
                "status": {k: status.get(k) for k in ("phase", "reason", "message", "conditions", "startTime",
                                                      "containerStatuses", "initContainerStatuses")},
            }
            if not snapshot["replica_sets"]:  # fallback candidate marking when ReplicaSets cannot be read
                trimmed["nexora_candidate"] = not pod["metadata"].get("deletionTimestamp") and image in [
                    c.get("image") for c in (pod.get("spec") or {}).get("containers") or []]
            snapshot["pods"].append(trimmed)
        names = {name} | {p["metadata"]["name"] for p in snapshot["pods"]} | {
            rs["metadata"]["name"] for rs in snapshot["replica_sets"]}
        try:
            events = serialize(self.core.list_namespaced_event(self.namespace, limit=500, _request_timeout=10))["items"]
            relevant = [e for e in events if (e.get("involvedObject") or {}).get("name") in names]
            relevant.sort(key=lambda e: str(e.get("lastTimestamp") or e.get("eventTime") or e.get("firstTimestamp") or ""))
            snapshot["events"] = [
                {"type": e.get("type"), "reason": e.get("reason"), "message": redact(e.get("message") or "")[:500],
                 "count": e.get("count"), "involvedObject": {k: (e.get("involvedObject") or {}).get(k) for k in ("kind", "name")},
                 "firstTimestamp": e.get("firstTimestamp"), "lastTimestamp": e.get("lastTimestamp") or e.get("eventTime")}
                for e in relevant[-event_limit:]
            ]
        except Exception as exc:
            snapshot["errors"].append(f"events unavailable ({type(exc).__name__})")
        return snapshot

    def failure_details(self, name):
        from backend.core.security import redact

        try:
            pods = self.pods(name)
            return [
                {
                    "pod": p["name"],
                    "phase": p["phase"],
                    "containers": [
                        {"name": c.get("name"), "state": redact(str(c.get("state", {})))[:1000]}
                        for c in p["containers"]
                    ],
                }
                for p in pods
            ]
        except Exception:
            return [{"message": "Pod diagnostics unavailable; verify API access and namespace permissions"}]


class WatchdogCluster(KubernetesService):
    """Read-mostly cluster access for the watchdog. Its only writes are clean-ups of objects that are
    already dead: a failed or overrun validation Job, and an operation Lease past its own expiry."""

    def __init__(self):
        super().__init__(write=True)
        from kubernetes import client

        self.batch = client.BatchV1Api(self.api_client)
        self.serialize = self.api_client.sanitize_for_serialization

    def validation_jobs(self):
        namespace = settings().validation_namespace
        return self.serialize(self.batch.list_namespaced_job(namespace, _request_timeout=10))["items"]

    def delete_validation_job(self, name):
        self.batch.delete_namespaced_job(valid_name(name), settings().validation_namespace,
                                         propagation_policy="Background", _request_timeout=10)

    def operation_lease(self):
        from kubernetes.client.exceptions import ApiException

        try:
            return self.serialize(self.coordination.read_namespaced_lease(LEASE_NAME, self.lease_namespace, _request_timeout=10))
        except ApiException as exc:
            if exc.status == 404:
                return None
            raise

    def lease_is_expired(self, lease):
        from datetime import datetime, timedelta, timezone

        spec, metadata = lease.get("spec") or {}, lease.get("metadata") or {}
        started = spec.get("renewTime") or spec.get("acquireTime") or metadata.get("creationTimestamp")
        if not started:
            return False
        started = datetime.fromisoformat(started.replace("Z", "+00:00"))
        return datetime.now(timezone.utc) > started + timedelta(seconds=spec.get("leaseDurationSeconds") or 600)

    def delete_expired_lease(self, lease):
        # The uid/resourceVersion preconditions never delete a Lease that was renewed or replaced.
        self.coordination.delete_namespaced_lease(
            LEASE_NAME, self.lease_namespace, _request_timeout=10,
            body={"preconditions": {"uid": lease["metadata"]["uid"], "resourceVersion": lease["metadata"]["resourceVersion"]}})

    def warning_events(self, namespace):
        """Warning events in a namespace (list only; the server filters on type)."""
        return self.serialize(self.core.list_namespaced_event(valid_name(namespace), field_selector="type=Warning",
                                                              _request_timeout=10))["items"]

    def pod_readiness(self, namespace):
        """{pod name: Ready} for the pods that exist in a namespace (list only)."""
        pods = self.core.list_namespaced_pod(valid_name(namespace), _request_timeout=10).items
        return {pod.metadata.name: any(c.type == "Ready" and c.status == "True" for c in (pod.status.conditions or []))
                for pod in pods}

    def argocd_applications(self):
        """Argo CD Applications (list only). An empty list when Argo CD is not installed: a cluster without
        the Application CRD (or its namespace) answers 404, which is not a failure of anything."""
        from kubernetes import client

        try:
            return client.CustomObjectsApi(self.api_client).list_namespaced_custom_object(
                "argoproj.io", "v1alpha1", ARGOCD_NAMESPACE, "applications", _request_timeout=10).get("items", [])
        except Exception as exc:
            if getattr(exc, "status", None) == 404:
                return []
            raise

    def stuck_deployments(self, namespace):
        stuck = []
        for item in self.serialize(self.apps.list_namespaced_deployment(valid_name(namespace), _request_timeout=10))["items"]:
            for condition in item.get("status", {}).get("conditions") or []:
                if condition.get("type") == "Progressing" and condition.get("reason") == "ProgressDeadlineExceeded":
                    stuck.append({"name": item["metadata"]["name"], "message": (condition.get("message") or "")[:300]})
        return stuck


    def record_verified_revisions(self, namespace):
        """Mark the revision a Deployment is running as its last verified healthy release, but only when it
        is healthy AND its declared business check returns the declared answer (HTTP 200 is not enough).
        Annotation-only patch: no rollout. Returns {deployment: revision} newly recorded."""
        import re as _re

        recorded = {}
        for item in self.serialize(self.apps.list_namespaced_deployment(valid_name(namespace), _request_timeout=10))["items"]:
            annotations = item["metadata"].get("annotations") or {}
            path, name = annotations.get("nexora.ai/functional-path"), item["metadata"]["name"]
            revision = annotations.get("deployment.kubernetes.io/revision")
            if not path or not revision or annotations.get("nexora.ai/verified-revision") == revision or not healthy(item):
                continue
            try:
                response = self.core.connect_get_namespaced_service_proxy_with_path(
                    name + ":http", namespace, path, _preload_content=False, _request_timeout=10)
                correct = response.status == 200 and bool(_re.search(annotations.get("nexora.ai/functional-expect", ".+"),
                                                                    response.data.decode(errors="replace")))
            except Exception:
                correct = False
            if correct:
                from datetime import datetime, timezone

                self.apps.patch_namespaced_deployment(name, namespace, {"metadata": {"annotations": {
                    "nexora.ai/verified-revision": revision,
                    "nexora.ai/verified-at": datetime.now(timezone.utc).isoformat()}}}, _request_timeout=10)
                recorded[name] = revision
        return recorded
