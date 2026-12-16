"""AI-powered self-healing: detect -> diagnose -> propose -> validate in isolation -> approve -> redeploy.

* Detection: Prometheus alerts arrive from Alertmanager (or an operator starts a run manually).
* Diagnosis: pod status, events, container logs, the workload's Prometheus metrics, the answer of its declared
  business check and the change made by its latest rollout go through the RAG diagnosis with incident memory.
* Remediation: the diagnosed failure maps to one bounded, reviewable change of the Deployment's pod
  template - more memory after an OOM kill, or a rollback to the previous ReplicaSet revision after a
  broken rollout. Anything else is left to a human with the diagnosis attached.
* Validation: the remediated template runs as a clone in the isolated nexora-validation namespace
  (deny-all network, restricted pod security, quota, Kyverno admission) and must become Ready and stay
  Ready without restarts.
* Approval: nothing changes in the target namespace until an operator approves the exact plan hash. The
  approval is a compare-and-set on the run status (one approval wins) and an append-only ApprovalRecord; the
  target Deployment must still be at the generation recorded when its evidence was collected, and the patch
  carries that generation as a JSON-patch test, so a Deployment changed meanwhile is refused as stale.
  The redeployment is verified; a failed one is reverted to the pre-approval template, and the revert itself is
  read back (generation observed, ready replicas) and recorded as verified or not.
* History: every status change goes through services.transitions (compare-and-set plus an append-only
  StateTransition row); background steps record the actor ``system:self-healing``. Runs a restart left in
  diagnosing, validating or approved are swept by services.lifecycle_recovery, never re-applied.

Only Deployments in settings().healing_namespaces are ever touched; NEXORA never heals its own platform.
"""
import copy
from datetime import datetime, timezone
import hashlib
import json
import logging
import re
import threading
import time

from prometheus_client import Counter

from backend.core.config import settings
from backend.core.security import redact
from backend.models.tables import HealingRun, Incident
from backend.services import approvals, incident_service, research, transitions
from backend.services.rag_service import diagnose

OPEN = {"detected", "diagnosing", "validating", "awaiting_approval", "approved"}
CRASH_REASONS = {"CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull", "CreateContainerConfigError",
                 "CreateContainerError", "RunContainerError", "InvalidImageName", "Error"}
FUNCTIONAL_ALERTS = {"NexoraLabAppIncorrect", "NexoraEndpointDown", "NexoraFunctionalCheckFailing"}
# Resource saturation with Ready pods: pod state alone never proves these cleared.
RESOURCE_ALERTS = {"NexoraHealingCPUThrottled"}
MAX_MEMORY_MI = 1024
MAX_CPU_M = 1000
VERIFY_SECONDS = 60
REVERT_VERIFY_SECONDS = 120  # how long a revert after a failed redeploy may take to roll out before it is "not verified"
REVERT_POLL_SECONDS = 3
HEALER = "system:self-healing"
LOG = logging.getLogger("nexora.healing")
OUTCOMES = Counter("nexora_healing_outcomes_total", "Self-healing run outcomes", ["outcome"])


def move(db, run, status, actor=HEALER, reason=None, **values):
    """Change the run's status with a transition row (compare-and-set on its current status)."""
    transitions.change(db, run, status, actor=actor, reason=reason or values.get("message") or status, **values)


def now():
    return datetime.now(timezone.utc)


def healable_namespaces():
    return {n.strip() for n in settings().healing_namespaces.split(",") if n.strip()}


def fingerprint(namespace, deployment):
    return hashlib.sha256(f"{namespace}/{deployment}".encode()).hexdigest()


def plan_hash(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()


# --------------------------------------------------------------------------- cluster access


class Cluster:
    """The only Kubernetes calls self-healing makes: read the target, run a validation clone, patch."""

    def __init__(self):
        import os

        from kubernetes import client, config

        if os.getenv("KUBERNETES_SERVICE_HOST"):
            config.load_incluster_config()
            api = client.ApiClient()
        else:
            path = settings().kube_write_config
            if not path:
                raise RuntimeError("Self-healing needs in-cluster credentials or KUBE_WRITE_CONFIG")
            api = config.new_client_from_config(config_file=path)
        self.apps, self.core = client.AppsV1Api(api), client.CoreV1Api(api)
        self.serialize = api.sanitize_for_serialization

    def deployment(self, namespace, name):
        return self.serialize(self.apps.read_namespaced_deployment(name, namespace, _request_timeout=10))

    def owner_deployment(self, namespace, pod):
        """The Deployment that owns a pod (pod -> ReplicaSet -> Deployment), or None."""
        item = self.core.read_namespaced_pod(pod, namespace, _request_timeout=10)
        for ref in item.metadata.owner_references or []:
            if ref.kind == "ReplicaSet":
                rs = self.apps.read_namespaced_replica_set(ref.name, namespace, _request_timeout=10)
                for owner in rs.metadata.owner_references or []:
                    if owner.kind == "Deployment":
                        return owner.name
        return None

    def evidence(self, namespace, name, metrics=True, business_check=True):
        """metrics / business_check False (research baselines C and D): those sources are not even queried."""
        deployment = self.deployment(namespace, name)
        selector = ",".join(f"{k}={v}" for k, v in deployment["spec"]["selector"]["matchLabels"].items())
        pods, logs = [], []
        for pod in self.serialize(self.core.list_namespaced_pod(namespace, label_selector=selector, _request_timeout=10))["items"]:
            for status in pod.get("status", {}).get("containerStatuses") or []:
                waiting = (status.get("state") or {}).get("waiting") or {}
                terminated = (status.get("lastState") or {}).get("terminated") or {}
                pods.append({"pod": pod["metadata"]["name"], "container": status["name"], "phase": pod["status"].get("phase"),
                             "ready": status.get("ready", False), "restarts": status.get("restartCount", 0),
                             "waiting_reason": waiting.get("reason", ""), "waiting_message": (waiting.get("message") or "")[:300],
                             "last_terminated_reason": terminated.get("reason", ""), "last_exit_code": terminated.get("exitCode")})
                for previous in (True, False):
                    try:
                        text = self.core.read_namespaced_pod_log(pod["metadata"]["name"], namespace, container=status["name"],
                                                                 previous=previous, tail_lines=60, _request_timeout=10)
                        if text:
                            logs.append({"pod": pod["metadata"]["name"], "previous": previous, "text": redact(text)[-6000:]})
                    except Exception:  # no previous instance, or the container never started
                        continue
        events = [
            {"reason": e.get("reason"), "type": e.get("type"), "message": (e.get("message") or "")[:300],
             "object": e.get("involvedObject", {}).get("name")}
            for e in self.serialize(self.core.list_namespaced_event(namespace, _request_timeout=10))["items"]
            if (e.get("involvedObject", {}).get("name") or "").startswith(name)
        ][-30:]
        revisions = []
        for rs in self.serialize(self.apps.list_namespaced_replica_set(namespace, label_selector=selector, _request_timeout=10))["items"]:
            if any(o.get("name") == name for o in rs["metadata"].get("ownerReferences") or []):
                revision = int(rs["metadata"].get("annotations", {}).get("deployment.kubernetes.io/revision", "0"))
                revisions.append({"revision": revision, "template": rs["spec"]["template"]})
        revisions.sort(key=lambda r: r["revision"])
        verified = (deployment["metadata"].get("annotations") or {}).get("nexora.ai/verified-revision")
        return {"namespace": namespace, "deployment": name, "template": deployment["spec"]["template"],
                # The spec version this evidence (and so the plan built from it) describes; checked at approval.
                "generation": deployment["metadata"].get("generation"),
                "resource_version": deployment["metadata"].get("resourceVersion"),
                "verified_revision": int(verified) if verified and verified.isdigit() else None,
                "replicas": deployment["spec"].get("replicas", 1), "pods": pods, "events": events, "logs": logs,
                "revisions": revisions[-4:],
                "business_check": self.business_check(namespace, name, deployment) if business_check else None,
                "metrics": prometheus_evidence(namespace, name) if metrics else {}}

    def business_check(self, namespace, name, deployment):
        """The workload's declared business request and whether it returned the declared answer; None when
        the Deployment declares no check (nexora.ai/functional-path / nexora.ai/functional-expect)."""
        annotations = deployment["metadata"].get("annotations") or {}
        path, expect = annotations.get("nexora.ai/functional-path"), annotations.get("nexora.ai/functional-expect", ".+")
        if not path:
            return None
        started = time.monotonic()
        try:
            response = self.core.connect_get_namespaced_service_proxy_with_path(
                name + ":http", namespace, path, _preload_content=False, _request_timeout=BUSINESS_CHECK_TIMEOUT)
            body = response.data.decode(errors="replace")
            return {"path": path, "expect": expect, "status": response.status, "body": redact(body)[:300],
                    "matches": response.status == 200 and bool(re.search(expect, body)),
                    "seconds": round(time.monotonic() - started, 1)}
        except Exception as exc:  # an HTTP error status arrives as ApiException with the status
            status = getattr(exc, "status", None)
            body = (getattr(exc, "body", None) or "")
            body = body.decode(errors="replace") if isinstance(body, bytes) else str(body)
            name = type(exc).__name__
            # urllib3 wraps a read timeout in MaxRetryError, so the class name alone hides it (live, 1 Dec).
            timed_out = "timeout" in name.lower() or "timed out" in str(exc).lower()
            return {"path": path, "expect": expect, "status": status, "body": redact(body)[:300], "matches": False,
                    "error": "timed out" if timed_out else name, "seconds": round(time.monotonic() - started, 1)}

    def run_clone(self, run_id, namespace, template, seconds):
        """Run the remediated template once in the isolated validation namespace and observe it."""
        from kubernetes.client.exceptions import ApiException

        target = settings().validation_namespace
        name = f"heal-{run_id}-validate"
        labels = {"app": name, "nexora.ai/healing-run": str(run_id)}
        pod = copy.deepcopy(template)
        pod["metadata"] = {"labels": labels}
        pod["spec"]["automountServiceAccountToken"] = False
        pod["spec"].pop("serviceAccountName", None)
        if any("secret" in volume for volume in pod["spec"].get("volumes", [])) or any(
            "secretKeyRef" in json.dumps(c.get("env", [])) or "secretRef" in json.dumps(c.get("envFrom", []))
            for c in pod["spec"]["containers"]
        ):
            return {"passed": False, "reason": "Template reads Secrets; secrets are never copied into the validation sandbox"}
        configmaps = []
        for volume in pod["spec"].get("volumes", []):
            if "configMap" in volume:
                source = self.core.read_namespaced_config_map(volume["configMap"]["name"], namespace, _request_timeout=10)
                copied = f"{name}-{volume['configMap']['name']}"[:63]
                self.core.create_namespaced_config_map(target, {"metadata": {"name": copied, "labels": labels},
                                                                "data": source.data or {}}, _request_timeout=10)
                configmaps.append(copied)
                volume["configMap"]["name"] = copied
        body = {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": name, "labels": labels},
                "spec": {"replicas": 1, "selector": {"matchLabels": labels}, "template": pod}}
        observed, started = [], time.monotonic()
        try:
            try:
                self.apps.create_namespaced_deployment(target, body, _request_timeout=15)
            except ApiException as exc:
                # Admission (Kyverno, pod security, quota) rejected the remediated template.
                return {"passed": False, "reason": "Rejected at admission: " + redact(str(exc.body or exc))[:400]}
            ready_since = None
            while time.monotonic() - started < seconds:
                pods = self.serialize(self.core.list_namespaced_pod(target, label_selector=f"app={name}", _request_timeout=10))["items"]
                statuses = [s for p in pods for s in (p.get("status", {}).get("containerStatuses") or [])]
                restarts = sum(s.get("restartCount", 0) for s in statuses)
                ready = bool(statuses) and all(s.get("ready") for s in statuses)
                waiting = sorted({((s.get("state") or {}).get("waiting") or {}).get("reason", "") for s in statuses} - {""})
                terminated = sorted({((s.get("lastState") or {}).get("terminated") or {}).get("reason", "") for s in statuses} - {""})
                observed.append({"t": round(time.monotonic() - started), "ready": ready, "restarts": restarts,
                                 "waiting": waiting, "last_terminated": terminated})
                if restarts or set(waiting) & CRASH_REASONS:
                    return {"passed": False, "reason": f"Clone failed in isolation: waiting {waiting}, last terminated {terminated}, restarts {restarts}",
                            "observed": observed[-8:], "namespace": target}
                ready_since = (ready_since or time.monotonic()) if ready else None
                # Ready, and still Ready with no restart for 30 s: survives start-up and the first load.
                if ready_since and time.monotonic() - ready_since >= 30:
                    return {"passed": True, "reason": "Clone became Ready and stayed Ready for 30 s without restarts",
                            "observed": observed[-8:], "namespace": target, "seconds": round(time.monotonic() - started)}
                time.sleep(3)
            return {"passed": False, "reason": f"Clone was not stably Ready within {seconds} s", "observed": observed[-8:], "namespace": target}
        finally:
            for call in (lambda: self.apps.delete_namespaced_deployment(name, target, propagation_policy="Foreground", _request_timeout=15),
                         *[lambda c=c: self.core.delete_namespaced_config_map(c, target, _request_timeout=10) for c in configmaps]):
                try:
                    call()
                except Exception:
                    LOG.warning("Validation clone cleanup incomplete for run %s", run_id)

    def replace_template(self, namespace, name, template, expected_generation=None):
        """Apply the template; returns the Deployment generation it produced (to detect later edits).

        With expected_generation the API server applies the patch only if the Deployment spec is still at that
        generation (JSON-patch "test"), so a change made after approval is never overwritten."""
        patch = [{"op": "replace", "path": "/spec/template", "value": template}]
        if expected_generation is not None:
            patch.insert(0, {"op": "test", "path": "/metadata/generation", "value": expected_generation})
        result = self.apps.patch_namespaced_deployment(name, namespace, patch, _request_timeout=15)
        return getattr(getattr(result, "metadata", None), "generation", None)

    def generation(self, namespace, name):
        return self.deployment(namespace, name)["metadata"].get("generation")

    def current_pod_hash(self, namespace, name, deployment):
        """pod-template-hash of the Deployment's current ReplicaSet (the one at its current revision)."""
        revision = (deployment["metadata"].get("annotations") or {}).get("deployment.kubernetes.io/revision")
        selector = ",".join(f"{k}={v}" for k, v in deployment["spec"]["selector"]["matchLabels"].items())
        for rs in self.serialize(self.apps.list_namespaced_replica_set(namespace, label_selector=selector, _request_timeout=10))["items"]:
            owned = any(o.get("name") == name for o in rs["metadata"].get("ownerReferences") or [])
            if owned and (rs["metadata"].get("annotations") or {}).get("deployment.kubernetes.io/revision") == revision:
                return (rs["metadata"].get("labels") or {}).get("pod-template-hash")
        return None

    def verify(self, namespace, name, template, seconds=60):
        """Correctness, not just a running container: the app's own health answer through its Service,
        the approved images in every running pod, the original failure cleared, and stability."""
        import json as _json

        images = sorted(c["image"] for c in template["spec"]["containers"])
        deployment = self.deployment(namespace, name)
        selector = ",".join(f"{k}={v}" for k, v in deployment["spec"]["selector"]["matchLabels"].items())
        checks, restarts, started = {}, None, time.monotonic()
        # Judge only the new release: a crash-looping pod of the old ReplicaSet that has not been
        # removed yet must not fail a correct fix (observed live on 1 Dec: a healed OOM was reverted).
        current = self.current_pod_hash(namespace, name, deployment)
        while True:
            pods = [p for p in self.serialize(self.core.list_namespaced_pod(namespace, label_selector=selector, _request_timeout=10))["items"]
                    if not p["metadata"].get("deletionTimestamp") and p.get("status", {}).get("phase") == "Running"
                    and (current is None or (p["metadata"].get("labels") or {}).get("pod-template-hash") == current)]
            statuses = [s for p in pods for s in (p.get("status", {}).get("containerStatuses") or [])]
            running_images = sorted(c["image"] for p in pods for c in p["spec"]["containers"])
            checks["approved_images_running"] = bool(pods) and all(i in images for i in running_images)
            checks["all_ready"] = bool(statuses) and all(s.get("ready") for s in statuses)
            checks["failure_cleared"] = not any(((s.get("state") or {}).get("waiting") or {}).get("reason") in CRASH_REASONS
                                               for s in statuses)
            total = sum(s.get("restartCount", 0) for s in statuses)
            restarts = total if restarts is None else restarts
            checks["no_restarts_during_observation"] = total == restarts
            try:
                response = self.core.connect_get_namespaced_service_proxy_with_path(
                    name + ":http", namespace, "health", _preload_content=False, _request_timeout=10)
                body = _json.loads(response.data)
                checks["functional_health"] = response.status == 200 and isinstance(body, dict) and body.get("status") == "ok"
            except Exception:
                checks["functional_health"] = False
            # Business logic: the declared request must return the declared answer, not just HTTP 200.
            business = self.business_check(namespace, name, deployment)
            if business is not None:
                checks["functional_output"] = business["matches"]
            if not all(checks.values()) or time.monotonic() - started >= seconds:
                break
            time.sleep(5)
        return {"passed": all(checks.values()), "checks": checks, "observed_seconds": round(time.monotonic() - started)}

    def wait_healthy(self, namespace, name, seconds):
        from backend.services.kubernetes_service import healthy

        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if healthy(self.deployment(namespace, name)):
                return True
            time.sleep(3)
        return False


# --------------------------------------------------------------------------- evidence

# Instant queries over the workload's own series. Each is bounded (5 s) and optional: when Prometheus is
# unreachable the diagnosis still runs on Kubernetes evidence, and the gap is stated, never filled in.
METRIC_QUERIES = {
    "restarts_15m": 'sum(increase(kube_pod_container_status_restarts_total{{namespace="{ns}",pod=~"{pods}"}}[15m]))',
    "memory_limit_ratio": 'max(max by (pod, container) (container_memory_working_set_bytes{{namespace="{ns}",pod=~"{pods}",'
                          'container!="",container!="POD"}}) / on (pod, container) max by (pod, container) '
                          '(kube_pod_container_resource_limits{{namespace="{ns}",pod=~"{pods}",resource="memory"}}))',
    "cpu_throttled_ratio": 'sum(rate(container_cpu_cfs_throttled_periods_total{{namespace="{ns}",pod=~"{pods}",container!=""}}[5m]))'
                           ' / sum(rate(container_cpu_cfs_periods_total{{namespace="{ns}",pod=~"{pods}",container!=""}}[5m]))',
    "probe_success": 'min(probe_success{{namespace="{ns}",deployment="{name}"}})',
    "unavailable_replicas": 'max(kube_deployment_status_replicas_unavailable{{namespace="{ns}",deployment="{name}"}})',
}
CPU_THROTTLED = 0.25
BUSINESS_CHECK_TIMEOUT = 10  # seconds; a business answer slower than this is a slow-response failure
MEMORY_NEAR_LIMIT = 0.9


def pod_pattern(name):
    """The PromQL string body of a regex matching the Deployment's pods (<name>-<template hash>-<suffix>).

    Kubernetes names hold only [a-z0-9.-], so "." is the only regex metacharacter, and inside a PromQL string
    its backslash must itself be escaped. re.escape alone is wrong here: it writes "\\-", which PromQL rejects
    as an unknown escape sequence (HTTP 400), so every query failed."""
    return re.escape(name).replace("\\-", "-").replace("\\", "\\\\") + "-[a-z0-9]+-[a-z0-9]+"


def prometheus_evidence(namespace, name):
    """{metric: value | None (no series) | "unavailable" (query failed)} for one workload."""
    import httpx

    values, pods = {}, pod_pattern(name)
    try:
        client = httpx.Client(timeout=5)
    except Exception:
        return {key: "unavailable" for key in METRIC_QUERIES}
    with client:
        for key, query in METRIC_QUERIES.items():
            try:
                response = client.get(settings().prometheus_url + "/api/v1/query",
                                      params={"query": query.format(ns=namespace, name=name, pods=pods)})
                response.raise_for_status()
                result = response.json()["data"]["result"]
                values[key] = round(float(result[0]["value"][1]), 3) if result else None
            except Exception:
                values[key] = "unavailable"
    return values


SECRET_NAME = re.compile(r"TOKEN|KEY|SECRET|PASSWORD|CREDENTIAL", re.I)


def template_change(evidence):
    """What the latest rollout changed: the current pod template against the newest older revision whose
    spec differs (images, environment, resources, probes). Values of secret-looking variables are masked."""
    current, revisions = evidence["template"], evidence.get("revisions") or []
    older = [r for r in revisions if r["template"].get("spec") != current.get("spec")]
    if not older:
        return None
    before = older[-1]
    to_revision = next((r["revision"] for r in reversed(revisions) if r["template"].get("spec") == current.get("spec")), None)

    def env(container):
        return {e["name"]: e["value"] if "value" in e else "<from reference>" for e in container.get("env") or []}

    def shown(key, value):
        return "<unset>" if value is None else "[REDACTED]" if SECRET_NAME.search(key) else value

    changes, old = [], {c["name"]: c for c in before["template"]["spec"]["containers"]}
    for container in current["spec"]["containers"]:
        name, previous = container["name"], old.get(container["name"])
        if previous is None:
            changes.append(f"container {name} added")
            continue
        if previous.get("image") != container.get("image"):
            changes.append(f"container {name} image {previous.get('image')} -> {container.get('image')}")
        a, b = env(previous), env(container)
        changes += [f"container {name} env {k}: {shown(k, a.get(k))} -> {shown(k, b.get(k))}"
                    for k in sorted(a.keys() | b.keys()) if a.get(k) != b.get(k)]
        for field in ("resources", "readinessProbe", "livenessProbe", "startupProbe", "command", "args"):
            if previous.get(field) != container.get(field):
                changes.append(f"container {name} {field} {json.dumps(previous.get(field), sort_keys=True)}"
                               f" -> {json.dumps(container.get(field), sort_keys=True)}")
    return {"from_revision": before["revision"], "to_revision": to_revision, "changes": changes[:20]}


# --------------------------------------------------------------------------- planning


def as_utc(moment):
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def incident_record(run, evidence, diagnosis, labels=()):
    """Structured incident fields from measured evidence (spec 11). Severity is observed, not guessed
    (services.severity): Ready replicas, crash loops, the business check's answer, metrics and the diagnosis'
    signatures, with the severity declared by the alerts or watchdog checks that reported it (labels) as one
    input, adjusted for the namespace's environment."""
    from backend.services import severity

    pods = evidence.get("pods") or []
    current = current_revision(evidence)
    assessed = severity.classify(namespace=run.namespace, labels=labels, pods=pods,
                                 business_check=evidence.get("business_check"), signals=diagnosis.get("signals"),
                                 metrics=evidence.get("metrics"))
    return {"application": f"{run.namespace}/{run.deployment}",
            "severity": assessed["severity"], "severity_reason": assessed["reason"],
            "category": incident_service.category(diagnosis), "confidence": diagnosis.get("confidence", ""),
            "image_digest": ",".join(sorted({c["image"] for c in evidence["template"]["spec"]["containers"]})),
            "deployment_version": f"revision {current}" if current is not None else None,
            "metrics": evidence.get("metrics") or {}, "events": evidence.get("events") or []}


def already_healthy(k, run, evidence):
    from backend.services.kubernetes_service import healthy

    if evidence.get("alert") in FUNCTIONAL_ALERTS | RESOURCE_ALERTS:
        return False  # wrong output or CPU starvation coexist with ready pods; never auto-clear them
    pods = evidence["pods"]
    failing = any(p["waiting_reason"] or not p["ready"] for p in pods)
    try:
        return bool(pods) and not failing and healthy(k.deployment(run.namespace, run.deployment))
    except Exception:
        return False


def diagnostic_events(events, recent=12, extra=4):
    """The newest events, plus up to `extra` older ones that carry a specific failure signature. Live 1 Dec: the
    kubelet's "probe failed ... statuscode: 404" events were older than the newest 12 of 30, so the cause was
    collected but never shown to the diagnosis."""
    from backend.services.rag_service import SIGNATURES

    specific = [re.compile(pattern, re.I) for _, pattern, _, _, is_specific in SIGNATURES if is_specific]
    tail = events[-recent:]
    older = [e for e in events[:-recent] if any(p.search(e.get("message") or "") for p in specific)][-extra:]
    return older + tail


PROBE_EVENT = re.compile(r"(Readiness|Liveness|Startup) probe failed", re.I)


def database_evidence(evidence):
    """The application's own log lines showing it cannot connect to a database, tied to the readiness of its
    pods and the kubelet's probe failures; None when no log line shows a database connection error."""
    from backend.services.rag_service import db_failure

    found = db_failure([line for item in evidence.get("logs") or [] for line in item["text"].splitlines()])
    if not found:
        return None
    pods = evidence.get("pods") or []
    return {**found, "containers": len(pods), "unready": sum(not p["ready"] for p in pods),
            "probe_failures": sum(1 for e in evidence.get("events") or [] if PROBE_EVENT.search(e.get("message") or ""))}


def evidence_log(evidence):
    """A failure log for the RAG diagnosis, assembled from Kubernetes evidence."""
    lines = [f"Deployment {evidence['namespace']}/{evidence['deployment']} is unhealthy (signal: {evidence.get('alert', 'manual')})."]
    for p in evidence["pods"]:
        lines.append(f"pod/{p['pod']} container {p['container']}: phase={p['phase']} ready={p['ready']} restarts={p['restarts']}"
                     + (f" waiting={p['waiting_reason']} {p['waiting_message']}" if p["waiting_reason"] else "")
                     + (f" last_terminated={p['last_terminated_reason']} exit_code={p['last_exit_code']}" if p["last_terminated_reason"] else ""))
    for e in diagnostic_events(evidence["events"]):
        lines.append(f"event {e['type']} {e['reason']} {e['object']}: {e['message']}")
    business = evidence.get("business_check")
    if business:
        verdict = ("answer matches" if business["matches"] else
                   "returned an unexpected answer" if business["status"] == 200 else "failed")
        if business.get("error") == "timed out":
            verdict = f"no answer within {business.get('seconds') or BUSINESS_CHECK_TIMEOUT} s"
        lines.append(f"business check GET /{business['path']}: HTTP {business['status']}; expected /{business['expect']}/;"
                     f" {verdict}: {business['body'][:200]}" + (f" (error: {business['error']})" if business.get("error") else ""))
    metrics = evidence.get("metrics") or {}
    if metrics:
        lines.append("metrics (Prometheus): " + " ".join(f"{k}={v}" for k, v in metrics.items()))
        throttled = metrics.get("cpu_throttled_ratio")
        if isinstance(throttled, (int, float)) and throttled >= CPU_THROTTLED:
            lines.append(f"CPU throttling: {round(throttled * 100)}% of CPU periods throttled by the container limit")
        memory = metrics.get("memory_limit_ratio")
        if isinstance(memory, (int, float)) and memory >= MEMORY_NEAR_LIMIT:
            lines.append(f"memory at {round(memory * 100)}% of the container limit")
    database = database_evidence(evidence)
    if database:
        lines.append(f"Database connectivity: {database['target'] or 'the database'} unreachable ({database['error']}) in "
                     f"{database['lines']} application log line(s); {database['unready']} of {database['containers']} "
                     f"container(s) not Ready" + (f"; {database['probe_failures']} probe failure event(s)"
                                                   if database["probe_failures"] else ""))
    change = template_change(evidence)
    if change and change["changes"]:
        lines.append(f"Pod template changed in revision {change['to_revision']} (from revision {change['from_revision']}): "
                     + "; ".join(change["changes"]))
    for item in evidence["logs"][-3:]:
        lines.append(f"--- logs of {item['pod']}{' (previous instance)' if item['previous'] else ''} ---")
        lines.extend(item["text"].splitlines()[-25:])
    return redact("\n".join(lines))[:30000]


def cpu_m(value):
    match = re.fullmatch(r"(\d+(?:\.\d+)?)(m)?", str(value or ""))
    if not match:
        return None
    return float(match.group(1)) if match.group(2) else float(match.group(1)) * 1000


def memory_mi(value):
    match = re.fullmatch(r"(\d+(?:\.\d+)?)(Ki|Mi|Gi|K|M|G)?", str(value or ""))
    if not match:
        return None
    number, unit = float(match.group(1)), match.group(2) or ""
    return number * {"Ki": 1 / 1024, "K": 1 / 1048.576, "Mi": 1, "M": 0.953674, "Gi": 1024, "G": 953.674, "": 1 / 1048576}[unit]


def plan_remediation(evidence, diagnosis):
    """Map the diagnosed failure to one bounded pod-template change, or None for a human."""
    template = evidence["template"]
    oom = sorted({p["container"] for p in evidence["pods"] if p["last_terminated_reason"] == "OOMKilled"})
    rationale = diagnosis.get("summary", "")
    precedent = [i for i in diagnosis.get("similar_incidents", []) if i.get("outcome", "").startswith("resolved")][:2]
    if oom:
        new = copy.deepcopy(template)
        changes = []
        for container in new["spec"]["containers"]:
            if container["name"] not in oom:
                continue
            limits = container.setdefault("resources", {}).setdefault("limits", {})
            current = memory_mi(limits.get("memory"))
            if current is None:
                return None
            target = min(int(current * 2), MAX_MEMORY_MI)
            if target <= current:
                return None  # already at the ceiling: more memory is not a bounded fix
            limits["memory"] = f"{target}Mi"
            changes.append({"container": container["name"], "memory_limit": [f"{int(current)}Mi", f"{target}Mi"]})
        return {"kind": "increase_memory", "level": 2, "summary": "Raise the memory limit of " + ", ".join(
                    f"{c['container']} from {c['memory_limit'][0]} to {c['memory_limit'][1]}" for c in changes),
                "changes": changes, "rationale": rationale, "precedent": precedent, "template": new}
    throttled = evidence.get("alert") in RESOURCE_ALERTS or "cpu_throttled" in (diagnosis.get("signals") or {})
    if throttled:
        new, changes = copy.deepcopy(template), []
        for container in new["spec"]["containers"]:
            limits = container.setdefault("resources", {}).setdefault("limits", {})
            current = cpu_m(limits.get("cpu"))
            if current is None:
                return None
            target = min(int(current * 2), MAX_CPU_M)
            if target <= current:
                return None  # already at the ceiling: more CPU is not a bounded fix
            limits["cpu"] = f"{target}m"
            changes.append({"container": container["name"], "cpu_limit": [f"{int(current)}m", f"{target}m"]})
        return {"kind": "increase_cpu", "level": 2, "summary": "Raise the CPU limit of " + ", ".join(
                    f"{c['container']} from {c['cpu_limit'][0]} to {c['cpu_limit'][1]}" for c in changes),
                "changes": changes, "rationale": rationale, "precedent": precedent, "template": new}
    found = diagnosis.get("signals") or {}
    unready = any(not p["ready"] for p in evidence["pods"])
    started, why = rollout_origin(evidence)
    change = template_change(evidence) or {"changes": []}
    if incident_service.category(diagnosis) == "db_connectivity":
        # NEXORA never changes a database. A rollback is the only action, and only when the evidence ties the
        # failure to the release: it began with a new revision, or that rollout changed the database settings.
        db_settings = any(DB_SETTING.search(c) for c in change["changes"])
        if started or (started is None and db_settings):
            return rollback_plan(evidence, rationale, precedent, why if started else
                                 "the latest rollout changed the database connection settings")
        return None
    if incident_service.category(diagnosis) == "probe_failing" and started is False:
        return None  # the probes began failing on a release verified healthy: rolling back undoes nothing
    # A functional probe failure (HTTP 503, or a wrong answer with HTTP 200) after a rollout is as much a
    # broken release as a crash loop: restore the previous revision.
    functional = evidence.get("alert") in FUNCTIONAL_ALERTS
    # A probe asking for a path the app does not serve keeps new pods unready even when only readiness is wrong
    # (no restarts, no waiting reason): that release is as broken as a crash loop. So does any failing probe on a
    # revision rolled out after the last verified one, or right after a rollout that changed the probes.
    probe_change = any(re.search(r" (readiness|liveness|startup)Probe ", c) for c in change["changes"])
    misprobed = unready and ("probe_path_missing" in found or ("probe_failing" in found and (started or probe_change)))
    crashing = functional or misprobed or {p["waiting_reason"] for p in evidence["pods"]} & CRASH_REASONS or any(
        p["restarts"] and not p["ready"] for p in evidence["pods"])
    if crashing:
        return rollback_plan(evidence, rationale, precedent)
    return None


DB_SETTING = re.compile(r" env (?:\w+_)?(?:DB|DATABASE\w*|POSTGRES\w*|PG\w*|MYSQL\w*|MARIADB\w*|MONGO\w*|REDIS\w*|SQL\w*|DSN)"
                        r"(?:_\w+)?: ", re.I)


def current_revision(evidence):
    return next((r["revision"] for r in reversed(evidence.get("revisions") or [])
                 if r["template"].get("spec") == evidence["template"].get("spec")), None)


def rollout_origin(evidence):
    """(started, reason): did the failure start with the current revision? True when it was rolled out after the
    last verified healthy revision (recorded by the watchdog after a passing business check), False when the current
    revision itself was verified healthy before failing, None when there is no verified revision to compare."""
    current, verified = current_revision(evidence), evidence.get("verified_revision")
    if current is None or verified is None:
        return None, "no verified healthy revision to compare the current one with"
    if current == verified:
        return False, f"revision {current} was verified healthy before this failure began"
    return True, f"revision {current} was rolled out after the last verified healthy revision {verified}"


def rollback_plan(evidence, rationale, precedent, reason=None):
    """Restore the last verified healthy release (recorded by the watchdog after a business check), not merely
    the previous revision: back-to-back bad releases make "previous" another broken one. None without one."""
    template = evidence["template"]
    previous = [r for r in evidence["revisions"][:-1] if r["template"]["spec"] != template["spec"]]
    verified = [r for r in previous if r["revision"] == evidence.get("verified_revision")]
    if not previous:
        return None
    target = verified[-1] if verified else previous[-1]
    restored = copy.deepcopy(target["template"])
    restored.setdefault("metadata", {}).pop("labels", None)
    restored["metadata"]["labels"] = template.get("metadata", {}).get("labels", {})
    old_images = [c["image"] for c in template["spec"]["containers"]]
    new_images = [c["image"] for c in restored["spec"]["containers"]]
    return {"kind": "rollback", "level": 2, "verified_target": bool(verified),
            "summary": f"Roll back to the pod template of ReplicaSet revision {target['revision']}"
                       + (" (last verified healthy release)" if verified else " (previous revision; none verified yet)"),
            "changes": [{"images": [old_images, new_images], "revision": target["revision"]}],
            "rationale": rationale + (f" Rollback justified: {reason}." if reason else ""), "precedent": precedent,
            "template": restored}


def recommendation(evidence, diagnosis):
    """What a human should do when no bounded automatic remediation applies, from the diagnosed evidence."""
    from backend.services.rag_service import probe_detail

    found = diagnosis.get("signals") or {}
    _, why = rollout_origin(evidence)
    if incident_service.category(diagnosis) == "db_connectivity":
        database = database_evidence(evidence) or {}
        target = f" {database['target']}" if database.get("target") else ""
        return (f"Database{target} unreachable ({database.get('error', 'connection error')}); the evidence does not tie it "
                f"to a release ({why}). NEXORA makes no automatic database change: check the database Service endpoints, "
                f"the credentials Secret and the network policy, or hand it to the database owner.")
    if incident_service.category(diagnosis) == "probe_failing":
        return (f"{probe_detail(found['probe_failing']) or 'Health probes fail'}; the evidence does not tie it to a "
                f"release ({why}). Check what the health endpoint depends on, the container's start-up and port, and the "
                "probe timeout.")
    return "Diagnosed; no bounded automatic remediation applies. Review the diagnosis."


# --------------------------------------------------------------------------- lifecycle


DETECT_LOCK = threading.Lock()
STALE_SECONDS = 1200


def detect(db, alerts, trigger="alert", cluster=None):
    """Create one run per unhealthy managed Deployment; an open run absorbs repeat alerts.

    Serialized: Alertmanager delivers alert groups concurrently, and two requests checking for an open
    run at the same moment would otherwise open two runs (two diagnoses, two competing recoveries)
    for one failure. An open run left undecided for STALE_SECONDS is superseded by a new detection,
    so a forgotten run can never block detection of later failures.
    """
    with DETECT_LOCK:
        return _detect(db, alerts, trigger, cluster)


def declared_severity(db, run):
    """[(source, level)] the alerts and watchdog findings handed to this run declared (their severity label)."""
    from backend.models.tables import OperationalEvent

    names = {"alertmanager": "alert label", "watchdog": "watchdog check"}
    return sorted({(names.get(e.source, e.source), e.severity)
                   for e in db.query(OperationalEvent).filter(OperationalEvent.healing_run_id == run.id) if e.severity})


def link_events(db, run, incident):
    """Alerts and watchdog findings handed to this run share its incident (one failure, one record)."""
    from backend.models.tables import OperationalEvent

    db.query(OperationalEvent).filter(OperationalEvent.healing_run_id == run.id,
                                      OperationalEvent.incident_id.is_(None)).update({"incident_id": incident.id})


def supersede(db, fingerprint_, reason, keep=None):
    for stale in db.query(HealingRun).filter(HealingRun.fingerprint == fingerprint_, HealingRun.status.in_(OPEN)).all():
        if keep is not None and stale.id == keep:
            continue
        try:
            move(db, stale, "superseded", message=reason)
        except transitions.TransitionConflict:
            continue  # it moved on meanwhile
        OUTCOMES.labels("superseded").inc()


def _detect(db, alerts, trigger, cluster):
    created = []
    allowed = healable_namespaces()
    for alert in alerts:
        labels = alert.get("labels", {})
        if alert.get("status", "firing") != "firing" or labels.get("namespace") not in allowed:
            continue
        namespace, deployment = labels["namespace"], labels.get("deployment")
        if not deployment and labels.get("pod"):
            deployment = resolve_deployment(cluster, namespace, labels["pod"])
        if not deployment:
            continue
        # Alert labels are free text: an alert naming a missing Deployment opened a run that then 404ed
        # (live finding). Watchdog findings come from listing the cluster, so they exist by construction.
        if trigger == "alert" and labels.get("deployment") and not exists(cluster, namespace, deployment):
            continue
        key = fingerprint(namespace, deployment)
        open_runs = db.query(HealingRun).filter(HealingRun.fingerprint == key, HealingRun.status.in_(OPEN)).all()
        moment = now()
        live = [r for r in open_runs if (moment - (r.updated_at if r.updated_at.tzinfo else r.updated_at.replace(tzinfo=timezone.utc))).total_seconds() < STALE_SECONDS]
        if live:
            continue
        if open_runs:
            supersede(db, key, f"Superseded: undecided for over {STALE_SECONDS // 60} min when a new failure was detected")
        run = HealingRun(trigger=trigger, fingerprint=key, namespace=namespace, deployment=deployment,
                         alert=labels.get("alertname", "manual"), message="Detected; collecting evidence",
                         status="detected")
        db.add(run)
        transitions.created(db, run, actor=HEALER, reason=f"{trigger}: {labels.get('alertname', 'manual')}")
        created.append(run)
    db.commit()
    return created


POD_NAME = re.compile(r"^(?P<deployment>[a-z0-9-]+?)-[a-z0-9]{8,10}-[a-z0-9]{5}$")


def exists(cluster, namespace, deployment):
    try:
        (cluster or Cluster()).deployment(namespace, deployment)
        return True
    except Exception:
        return False


def resolve_deployment(cluster, namespace, pod):
    """The Deployment behind a pod. Alerts can arrive after the pod was replaced (a 404 on lookup); its
    name still encodes the Deployment, which is used only if that Deployment exists."""
    k = cluster or Cluster()
    try:
        return k.owner_deployment(namespace, pod)
    except Exception:
        match = POD_NAME.match(pod)
        if not match:
            return None
        try:
            k.deployment(namespace, match["deployment"])
            return match["deployment"]
        except Exception:
            return None


def schedule(run_id):
    threading.Thread(target=process, args=(run_id,), daemon=True, name=f"nexora-healing-{run_id}").start()


def process(run_id, factory=None, cluster=None):
    from backend.core.telemetry import request_id

    token = request_id.set(f"healing-{run_id}")
    try:
        _process(run_id, factory, cluster)
    finally:
        request_id.reset(token)


def _process(run_id, factory=None, cluster=None):
    from backend.core.database import SessionLocal

    with (factory or SessionLocal)() as db:
        run = db.get(HealingRun, run_id)
        # Read per run, never cached: the operator switches baselines between experiments without a redeploy.
        baseline = research.current(db)
        features = research.profile(baseline)
        run.evidence_json = {"research_baseline": baseline}
        if not features["self_healing"]:
            # Baseline B (conventional automation): NEXORA neither diagnoses nor changes anything; only
            # Kubernetes' own mechanisms can recover the workload.
            move(db, run, "skipped_baseline", resolved_at=now(),
                 message="Research baseline B: self-healing disabled; no diagnosis, no change (Kubernetes only)")
            OUTCOMES.labels("skipped_baseline").inc()
            db.commit()
            return
        try:
            k = cluster or Cluster()
            move(db, run, "diagnosing", message="Collecting pod status, events and logs")
            db.commit()
            if features["metrics"] and features["business_check"]:
                evidence = k.evidence(run.namespace, run.deployment)
            else:
                evidence = k.evidence(run.namespace, run.deployment, metrics=features["metrics"],
                                      business_check=features["business_check"])
            evidence["alert"] = run.alert
            if already_healthy(k, run, evidence):
                # The failure cleared before evidence was collected (e.g. a late alert for a replaced
                # pod): nothing to diagnose or change, and no model call is spent on a healthy workload.
                move(db, run, "cleared", resolved_at=now(),
                     message="Deployment was already healthy when evidence was collected; no action taken")
                OUTCOMES.labels("cleared").inc()
                db.commit()
                return
            log = evidence_log(evidence)
            diagnose_fn = diagnose if baseline == "E" else (lambda text, past: diagnose(text, past, baseline=baseline))
            _, incident, diagnosis = incident_service.diagnose_with_memory(db, log, diagnose_fn, source="self-healing",
                                                                           recall=features["memory"])
            run.incident_id, run.diagnosed_at = incident.id, now()
            incident_service.enrich(db, incident, **incident_record(run, evidence, diagnosis, declared_severity(db, run)))
            link_events(db, run, incident)
            run.evidence_json = {k: v for k, v in evidence.items() if k != "revisions"} | {
                "revisions": [r["revision"] for r in evidence["revisions"]], "diagnosis": diagnosis,
                "research_baseline": baseline}
            plan = plan_remediation(evidence, diagnosis)
            if plan is None:
                advice = recommendation(evidence, diagnosis)[:1000]
                run.evidence_json = {**run.evidence_json, "recommendation": advice}
                move(db, run, "needs_human", message=advice, reason="no bounded automatic remediation applies")
                db.commit()
                return
            run.plan_json, run.content_hash = plan, plan_hash(plan)
            move(db, run, "validating", message="Running the remediated template in the isolated validation namespace")
            db.commit()
            result = k.run_clone(run.id, run.namespace, plan["template"], settings().healing_validation_seconds)
            # The Deployment version the plan was built from: approval refuses to apply it to any other version.
            target = {"generation": evidence.get("generation"), "resource_version": evidence.get("resource_version")}
            run.validation_json, run.validated_at = {**result, "target": target}, now()
            incident_service.update(db, incident, fix={"explanation": plan["summary"], "file_path": f"deployment/{run.deployment}"},
                                    validation_status="passed" if result["passed"] else "failed",
                                    deployment_status="awaiting_approval" if result["passed"] else "not_deployed")
            move(db, run, "awaiting_approval" if result["passed"] else "validation_failed",
                 message=("Validated in isolation; awaiting operator approval to redeploy" if result["passed"]
                          else "Remediation failed isolated validation: " + result["reason"]))
            if not result["passed"]:
                OUTCOMES.labels("validation_failed").inc()
            db.commit()
        except Exception as exc:
            db.rollback()
            run = db.get(HealingRun, run_id)
            message = f"Self-healing stopped: {type(exc).__name__}: {redact(str(exc))[:300]}"
            try:
                move(db, run, "failed", message=message)
                db.commit()
            except (transitions.TransitionConflict, transitions.IllegalTransition):
                db.rollback()  # superseded or swept meanwhile: that state stands
            LOG.warning("Healing run %s failed: %s", run_id, type(exc).__name__)


def approve(db, run, content_hash, actor, cluster=None, role="operator"):
    if run.status != "awaiting_approval":
        raise ValueError(f"Run is {run.status}; only a validated plan awaiting approval can be applied")
    if content_hash != run.content_hash or plan_hash(run.plan_json) != run.content_hash:
        raise ValueError("Approval hash does not match the validated plan")
    # Read the target first: an unreachable cluster leaves the run awaiting approval, as before.
    k = cluster or Cluster()
    current = k.deployment(run.namespace, run.deployment)
    # Compare-and-set: of two concurrent approvals exactly one moves the run out of awaiting_approval, and only
    # that one goes on to change the cluster. approved_by is written here once and never by a later transition.
    try:
        move(db, run, "approved", actor=actor, expected="awaiting_approval",
             where=(HealingRun.content_hash == content_hash,), approved_by=actor,
             message="Approved; redeploying the validated template", reason=f"approved plan {content_hash}")
    except transitions.TransitionConflict as exc:
        db.rollback()
        db.refresh(run)
        raise ValueError(f"Run is {run.status}; it was approved or changed by another request") from exc
    recorded = ((run.validation_json or {}).get("target") or {}).get("generation")
    try:
        approvals.record(db, subject_type=approvals.HEALING, subject_id=run.id, content_hash=content_hash,
                         approver=actor, role=role, use_key=f"healing_run:{run.id}",
                         reason=f"redeploy {run.namespace}/{run.deployment} validated at generation {recorded}")
    except approvals.AlreadyApproved as exc:  # record() rolled the status change back
        db.refresh(run)
        raise ValueError("This run was already approved; an approval is single use") from exc
    db.commit()
    db.refresh(run)
    incident = db.get(Incident, run.incident_id) if run.incident_id else None
    observed = (current.get("metadata") or {}).get("generation")
    if recorded is None or observed != recorded:
        # The plan was built from another version of the Deployment: applying it could undo someone's change.
        move(db, run, "stale", actor=actor, resolved_at=now(),
             message=(f"Approved, but not applied: the Deployment changed since validation (generation {recorded} "
                      f"-> {observed}); start a new run"))
        if incident:
            incident_service.update(db, incident, deployment_status="not_deployed")
        OUTCOMES.labels("stale").inc()
        db.commit()
        raise ValueError(f"Stale plan: the Deployment is at generation {observed}, the plan was validated against "
                         f"generation {recorded}; start a new run")
    before = current["spec"]["template"]
    try:
        applied = k.replace_template(run.namespace, run.deployment, run.plan_json["template"],
                                     expected_generation=recorded)
    except Exception as exc:
        # Typically the generation test failed: the Deployment changed between approval and apply.
        move(db, run, "redeploy_failed", actor=actor, resolved_at=now(),
             message=(f"Redeploy was not applied ({type(exc).__name__}); the Deployment may have changed after "
                      "approval. Nothing was changed; start a new run"))
        if incident:
            incident_service.update(db, incident, deployment_status="not_deployed")
        OUTCOMES.labels(run.status).inc()
        db.commit()
        raise ValueError(run.message) from exc
    verification = {"passed": False, "checks": {"rollout_healthy": False}}
    if k.wait_healthy(run.namespace, run.deployment, 180):
        verification = k.verify(run.namespace, run.deployment, run.plan_json["template"], VERIFY_SECONDS)
    run.validation_json = {**(run.validation_json or {}), "post_deploy_verification": verification}
    if verification["passed"]:
        move(db, run, "healed", actor=actor, resolved_at=now(),
             message="Redeployed and verified: functional health, approved images, failure cleared, stable")
        supersede(db, run.fingerprint, f"Superseded: run #{run.id} healed this Deployment", keep=run.id)
        if incident:
            # Only a verified outcome becomes trusted remediation knowledge.
            incident_service.update(db, incident, deployment_status="deployed", resolution=run.plan_json["summary"])
            passed = ", ".join(sorted(verification["checks"]))
            incident_service.enrich(db, incident, recovery_seconds=round((run.resolved_at - as_utc(run.detected_at)).total_seconds(), 1),
                                    lessons_learned=f"{incident.category}: '{run.plan_json['summary']}' restored the "
                                                    f"service; verified by {passed}.")
    else:
        failed = sorted(name for name, ok in verification["checks"].items() if not ok)
        reverted = False
        if applied is not None and k.generation(run.namespace, run.deployment) != applied:
            # Someone else changed the Deployment while it was verified: reverting would overwrite their
            # change with the old (failing) template (observed live on 1 Dec). Leave it to them.
            message = ("Post-deploy verification failed (" + ", ".join(failed) + "); the Deployment was changed by "
                       "another actor meanwhile, so it was not reverted")
        else:
            revert = revert_template(k, run.namespace, run.deployment, before)
            run.validation_json = {**run.validation_json, "revert_verification": revert}
            reverted = revert["verified"]
            message = "Post-deploy verification failed (" + ", ".join(failed) + "); " + revert["summary"]
        move(db, run, "redeploy_failed", actor=actor, message=message, validation_json=run.validation_json)
        if incident:
            incident_service.update(db, incident, deployment_status="rolled_back" if reverted else "unverified")
            # A failed fix is remembered, labelled as failed, and never becomes trusted knowledge.
            incident_service.enrich(db, incident, lessons_learned=f"{incident.category}: '{run.plan_json['summary']}' did not "
                                                                  f"restore the service (failed: {', '.join(failed)}).")
    OUTCOMES.labels(run.status).inc()
    db.commit()
    return run


def revert_template(k, namespace, name, template):
    """Re-apply the pre-approval template after a failed redeploy, then read the Deployment back until the revert's
    generation is observed by the controller with every replica updated and ready (or REVERT_VERIFY_SECONDS pass)."""
    try:
        generation = k.replace_template(namespace, name, template)
    except Exception as exc:
        return {"applied": False, "verified": False, "error": type(exc).__name__,
                "summary": f"the revert to the pre-approval template could not be applied ({type(exc).__name__}); "
                           "inspect the Deployment"}
    deadline = time.monotonic() + REVERT_VERIFY_SECONDS
    while True:
        try:
            current = k.deployment(namespace, name)
        except Exception as exc:
            observed = {"error": type(exc).__name__}
            verified = False
        else:
            meta, spec, status = current.get("metadata") or {}, current.get("spec") or {}, current.get("status") or {}
            wanted = spec.get("replicas", 1)
            observed = {"generation": meta.get("generation"), "observed_generation": status.get("observedGeneration"),
                        "replicas": wanted, "updated_replicas": status.get("updatedReplicas") or 0,
                        "ready_replicas": status.get("readyReplicas") or 0}
            verified = ((generation is None or observed["generation"] == generation)
                        and observed["observed_generation"] == observed["generation"]
                        and observed["updated_replicas"] >= wanted and observed["ready_replicas"] >= wanted)
        if verified or time.monotonic() >= deadline:
            break
        time.sleep(REVERT_POLL_SECONDS)
    detail = (f"generation {observed.get('generation')}, observed {observed.get('observed_generation')}, "
              f"{observed.get('ready_replicas')}/{observed.get('replicas')} ready") if "error" not in observed else (
              f"the Deployment could not be read back ({observed['error']})")
    summary = ("reverted to the pre-approval template; revert verified (" + detail + ")" if verified else
               f"reverted to the pre-approval template, but the revert was not verified within "
               f"{REVERT_VERIFY_SECONDS} s ({detail}); inspect the Deployment")
    return {"applied": True, "verified": verified, "expected_generation": generation, **observed, "summary": summary}


def reject(db, run, actor, reason=""):
    if run.status not in {"awaiting_approval", "validation_failed", "needs_human"}:
        raise ValueError(f"Run is {run.status} and cannot be rejected")
    # approved_by only ever names the approver; the rejecting operator is named in the message.
    try:
        move(db, run, "rejected", actor=actor, expected={"awaiting_approval", "validation_failed", "needs_human"},
             message=f"Rejected by operator {actor}" + (f": {reason}" if reason else ""))
    except transitions.TransitionConflict as exc:
        db.rollback()
        db.refresh(run)
        raise ValueError(f"Run is {run.status} and cannot be rejected") from exc
    if run.incident_id and (incident := db.get(Incident, run.incident_id)):
        incident_service.update(db, incident, deployment_status="rejected", resolution=run.message)
    db.commit()
    return run


def view(run, detail=False):
    data = {"id": run.id, "trigger": run.trigger, "namespace": run.namespace, "deployment": run.deployment,
            "alert": run.alert, "status": run.status, "message": run.message, "incident_id": run.incident_id,
            "plan": {k: v for k, v in (run.plan_json or {}).items() if k != "template"},
            "validation": run.validation_json, "content_hash": run.content_hash, "approved_by": run.approved_by,
            "research_baseline": (run.evidence_json or {}).get("research_baseline"),
            **{f: getattr(run, f).isoformat() if getattr(run, f) else None
               for f in ["detected_at", "diagnosed_at", "validated_at", "resolved_at"]}}
    if detail:
        data["evidence"] = run.evidence_json
        data["template"] = (run.plan_json or {}).get("template")
    return data
