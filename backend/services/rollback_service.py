import copy
import json
import time
from fastapi import HTTPException
from backend.core.config import settings
from backend.services.kubernetes_service import healthy
from backend.models.tables import Deployment, RollbackEvent
from backend.core.telemetry import operation, OUTCOMES
from backend.services.environments import PRODUCTION, environment, running_digest

HEALTHY_TEMPLATE = "nexora.ai/healthy-template"
HEALTHY_REVISION = "nexora.ai/healthy-revision"


def contains_expected(actual, expected):
    """Compare the approved fields while allowing Kubernetes-added defaults."""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(key in actual and contains_expected(actual[key], value) for key, value in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(contains_expected(a, e) for a, e in zip(actual, expected))
    return actual == expected


def wait_healthy(kube, name):
    deadline = time.monotonic() + getattr(kube, "rollout_timeout", settings().rollout_timeout)
    while time.monotonic() < deadline:
        current = kube.raw(name)
        if healthy(current):
            return current
        if any(
            c.get("type") == "Progressing" and c.get("reason") == "ProgressDeadlineExceeded"
            for c in current.get("status", {}).get("conditions", [])
        ):
            raise TimeoutError("Kubernetes progress deadline exceeded")
        time.sleep(2)
    raise TimeoutError("Deployment readiness verification timed out")


def record_deployment(db, kube, data, status, project_id=None, image_digest=""):
    row = Deployment(
        project_id=project_id,
        namespace=kube.namespace,
        environment=getattr(kube, "environment", PRODUCTION),
        deployment_name=data["metadata"]["name"],
        image_reference=data["spec"]["template"]["spec"]["containers"][0]["image"],
        image_digest=image_digest,
        revision=(data["metadata"].get("annotations") or {}).get("deployment.kubernetes.io/revision", ""),
        status=status,
    )
    db.add(row)
    db.commit()
    return row


def restore(kube, name, db, reason, previous, failed, deployment_id=None):
    event = RollbackEvent(
        deployment_id=deployment_id, deployment_name=name, failed_revision=failed, reason=reason, status="attempting"
    )
    db.add(event)
    db.commit()
    try:
        # JSON Patch replaces the complete pod template, preserving its trusted probes/resources.
        kube.patch(name, {"spec": {"template": previous}})
        recovered = wait_healthy(kube, name)
        if not contains_expected(recovered["spec"]["template"]["spec"]["containers"], previous["spec"]["containers"]):
            raise RuntimeError("Recovered containers differ from the reviewed previous template")
        kube.smoke(name)
        event.status = "recovered"
        OUTCOMES.labels("recovery", "recovered").inc()
        event.restored_revision = (
            (recovered["metadata"].get("annotations") or {}).get("deployment.kubernetes.io/revision", "")
        )
        record_deployment(db, kube, recovered, "recovered")
    except Exception as exc:
        event.status = "rollback_failed"
        OUTCOMES.labels("recovery", "rollback_failed").inc()
        event.reason += f"; recovery verification failed: {type(exc).__name__}"
    db.commit()
    return {"rollback_event_id": event.id, "status": event.status, "restored_revision": event.restored_revision}


@operation("rollback")
def rollback(kube, name, db, reason):
    kube.acquire(name)
    try:
        current = kube.raw(name)
        annotations = current["metadata"].get("annotations") or {}
        saved = annotations.get(HEALTHY_TEMPLATE)
        if not saved:
            raise HTTPException(409, "No verified previous healthy template is recorded")
        return restore(
            kube, name, db, reason, json.loads(saved), annotations.get("deployment.kubernetes.io/revision", "")
        )
    finally:
        kube.release()


@operation("deployment")
def deploy(kube, name, image, db, project_id=None, expected_digest=""):
    """Release `image` to the environment `kube` targets. A production promotion passes the digest
    staging verified; a rollout whose pods resolve any other digest fails and is recovered."""
    target = environment(getattr(kube, "environment", PRODUCTION))
    kube.acquire(name)
    try:
        before = kube.raw(name)
        if not healthy(before):
            raise HTTPException(409, "Existing release must be healthy before replacing it")
        template = copy.deepcopy(before["spec"]["template"])
        for container in template["spec"]["containers"]:
            if container["name"] == "app":
                container["image"] = image
                container["resources"] = copy.deepcopy(target.resources)
                container["startupProbe"] = {
                    "httpGet": {"path": "/health", "port": 8000},
                    "periodSeconds": 3,
                    "failureThreshold": 30,
                }
        if not any(c["name"] == "app" for c in template["spec"]["containers"]):
            raise HTTPException(409, "Deployment has no app container")
        previous = before["spec"]["template"]
        annotations = {
            HEALTHY_TEMPLATE: json.dumps(previous),
            HEALTHY_REVISION: (before["metadata"].get("annotations") or {}).get("deployment.kubernetes.io/revision", ""),
        }
        kube.patch(
            name,
            {
                "metadata": {"annotations": annotations},
                "spec": {
                    "template": template,
                    "strategy": {"type": "RollingUpdate", "rollingUpdate": {"maxUnavailable": 0, "maxSurge": 1}},
                    "replicas": target.replicas,
                },
            },
        )
        try:
            current = wait_healthy(kube, name)
            if not contains_expected(current["spec"]["template"]["spec"]["containers"], template["spec"]["containers"]):
                raise RuntimeError("Unexpected image during rollout verification")
            kube.smoke(name)
            digest = running_digest(kube, name, image)
            if expected_digest and digest != expected_digest:
                raise RuntimeError("Running image digest differs from the digest verified in staging")
            row = record_deployment(db, kube, current, "healthy", project_id, digest)
            OUTCOMES.labels("release", "healthy").inc()
            return {
                "status": "healthy",
                "deployment_id": row.id,
                "image": image,
                "environment": target.name,
                "image_digest": digest,
            }
        except Exception as exc:
            try:
                failed = kube.raw(name)
            except Exception:
                failed = copy.deepcopy(before)
                failed["spec"]["template"] = template
                failed["metadata"]["annotations"]["deployment.kubernetes.io/revision"] = "unknown"
            diagnostics = kube.failure_details(name) if hasattr(kube, "failure_details") else []
            row = record_deployment(db, kube, failed, "failed", project_id)
            result = restore(
                kube,
                name,
                db,
                f"New release failed: {type(exc).__name__}",
                previous,
                (failed["metadata"].get("annotations") or {}).get("deployment.kubernetes.io/revision", ""),
                row.id,
            )
            OUTCOMES.labels("release", "deployment_failed").inc()
            details = diagnostics
            return {
                "status": "deployment_failed",
                "environment": target.name,
                "image": image,
                "recovery": result,
                "cause": type(exc).__name__,
                "diagnostics": details,
            }
    finally:
        kube.release()
