import copy
import json
import time
from fastapi import HTTPException
from backend.core.config import settings
from backend.services.kubernetes_service import healthy
from backend.models.tables import Deployment, RollbackEvent

HEALTHY_TEMPLATE = "nexora.ai/healthy-template"
HEALTHY_REVISION = "nexora.ai/healthy-revision"


def wait_healthy(kube, name):
    deadline = time.monotonic() + settings().rollout_timeout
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


def record_deployment(db, kube, data, status, project_id=None):
    row = Deployment(
        project_id=project_id,
        namespace=kube.namespace,
        deployment_name=data["metadata"]["name"],
        image_reference=data["spec"]["template"]["spec"]["containers"][0]["image"],
        revision=data["metadata"].get("annotations", {}).get("deployment.kubernetes.io/revision", ""),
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
        if recovered["spec"]["template"]["spec"]["containers"] != previous["spec"]["containers"]:
            raise RuntimeError("Recovered containers differ from the reviewed previous template")
        event.status = "recovered"
        event.restored_revision = (
            recovered["metadata"].get("annotations", {}).get("deployment.kubernetes.io/revision", "")
        )
        record_deployment(db, kube, recovered, "recovered")
    except Exception as exc:
        event.status = "rollback_failed"
        event.reason += f"; recovery verification failed: {type(exc).__name__}"
    db.commit()
    return {"rollback_event_id": event.id, "status": event.status, "restored_revision": event.restored_revision}


def rollback(kube, name, db, reason):
    kube.acquire(name)
    try:
        current = kube.raw(name)
        annotations = current["metadata"].get("annotations", {})
        saved = annotations.get(HEALTHY_TEMPLATE)
        if not saved:
            raise HTTPException(409, "No verified previous healthy template is recorded")
        return restore(
            kube, name, db, reason, json.loads(saved), annotations.get("deployment.kubernetes.io/revision", "")
        )
    finally:
        kube.release()


def deploy(kube, name, image, db, project_id=None):
    kube.acquire(name)
    try:
        before = kube.raw(name)
        if not healthy(before):
            raise HTTPException(409, "Existing release must be healthy before replacing it")
        template = copy.deepcopy(before["spec"]["template"])
        for container in template["spec"]["containers"]:
            if container["name"] == "app":
                container["image"] = image
        if not any(c["name"] == "app" for c in template["spec"]["containers"]):
            raise HTTPException(409, "Deployment has no app container")
        previous = before["spec"]["template"]
        annotations = {
            HEALTHY_TEMPLATE: json.dumps(previous),
            HEALTHY_REVISION: before["metadata"].get("annotations", {}).get("deployment.kubernetes.io/revision", ""),
        }
        kube.patch(name, {"metadata": {"annotations": annotations}, "spec": {"template": template}})
        try:
            current = wait_healthy(kube, name)
            if current["spec"]["template"]["spec"]["containers"] != template["spec"]["containers"]:
                raise RuntimeError("Unexpected image during rollout verification")
            row = record_deployment(db, kube, current, "healthy", project_id)
            return {"status": "healthy", "deployment_id": row.id, "image": image}
        except Exception as exc:
            try:
                failed = kube.raw(name)
            except Exception:
                failed = copy.deepcopy(before)
                failed["spec"]["template"] = template
                failed["metadata"]["annotations"]["deployment.kubernetes.io/revision"] = "unknown"
            row = record_deployment(db, kube, failed, "failed", project_id)
            result = restore(
                kube,
                name,
                db,
                f"New release failed: {type(exc).__name__}",
                previous,
                failed["metadata"].get("annotations", {}).get("deployment.kubernetes.io/revision", ""),
                row.id,
            )
            return {"status": "deployment_failed", "image": image, "recovery": result}
    finally:
        kube.release()
