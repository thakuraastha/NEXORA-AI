import copy
import json
import time
from fastapi import HTTPException
from backend.core.config import settings
from backend.services.kubernetes_service import healthy
from backend.models.tables import Deployment, OperationReceipt, RollbackEvent
from backend.core.telemetry import operation, OUTCOMES
from backend.services.environments import PRODUCTION, environment, running_digest
from backend.services.rollout_classifier import (
    HEALTH_CHECK_FAILURE, HEALTHY, INFRASTRUCTURE_FAILURE, MESSAGES, READINESS_PROBE_FAILURE, Classification,
)
from backend.services.rollout_verification import deadlines_for, verify_rollout

HEALTHY_TEMPLATE = "nexora.ai/healthy-template"
HEALTHY_REVISION = "nexora.ai/healthy-revision"


def failure_receipt_id(deployment_id):
    return f"release-failure:{deployment_id}"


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


class RolloutRejected(Exception):
    """The phased verification rejected the release; `outcome` carries its class, evidence and timings."""

    def __init__(self, outcome):
        super().__init__(outcome.classification.message)
        self.outcome = outcome


def classify_exception(exc):
    """Class for a failure that did not come from the phased verifier: an observer without pod/event access
    (wait_healthy fallback), a smoke failure on that path, or a check that runs after acceptance."""
    text = str(exc)[:200]
    if isinstance(exc, TimeoutError):
        return Classification(READINESS_PROBE_FAILURE, MESSAGES[READINESS_PROBE_FAILURE], [
            f"single rollout deadline expired: {text}",
            "observer has no pod/event access: the phase that ran out of time is not known"], "readiness")
    if isinstance(exc, RuntimeError) and ("health endpoint" in text or "smoke endpoint" in text):
        return Classification(HEALTH_CHECK_FAILURE, MESSAGES[HEALTH_CHECK_FAILURE], [text], "health_check")
    if isinstance(exc, RuntimeError) and "digest" in text:
        return Classification(INFRASTRUCTURE_FAILURE, "The pods run an image digest other than the one verified in "
                              "staging (the registry served a different image for this reference)", [text], "accepted")
    if isinstance(exc, RuntimeError) and "Unexpected image" in text:
        return Classification(INFRASTRUCTURE_FAILURE, "Kubernetes runs a pod template other than the one NEXORA "
                              "applied (a concurrent change to the Deployment)", [text], "accepted")
    return Classification(INFRASTRUCTURE_FAILURE, MESSAGES[INFRASTRUCTURE_FAILURE],
                          [f"{type(exc).__name__} while verifying the release"], None)


def verify_release(kube, name):
    """Phased verification when the controller can observe pods and events, else the single-deadline wait.
    Returns (deployment, outcome); outcome is None on the fallback path."""
    if not hasattr(kube, "rollout_snapshot"):
        current = wait_healthy(kube, name)
        kube.smoke(name)
        return current, None
    outcome = verify_rollout(kube, name, deadlines_for(kube), smoke=kube.smoke)
    if not outcome.accepted:
        raise RolloutRejected(outcome)
    return outcome.deployment, outcome


def failure_record(exc, deadlines):
    """The stored and returned description of a rejected release. `cause` keeps the exception name the API
    returned before failure classes existed (TimeoutError for an expired deadline, RuntimeError otherwise)."""
    from backend.core.security import redact

    if isinstance(exc, RolloutRejected):
        outcome = exc.outcome
        classification = outcome.classification
        cause = "TimeoutError" if outcome.expired else "RuntimeError"
        extra = {"expired_deadline": outcome.expired, "timings": outcome.timings, "restarts": outcome.restarts}
    else:
        classification = classify_exception(exc)
        cause = type(exc).__name__
        extra = {"expired_deadline": None, "timings": {}, "restarts": {}}
    return {
        "failure_class": classification.failure_class,
        "message": classification.message,
        "evidence": [redact(line) for line in classification.evidence],
        "phase": classification.phase,
        "cause": cause,
        "deadlines": deadlines.as_dict(),
        **extra,
    }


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
        deadlines = deadlines_for(kube)
        try:
            current, outcome = verify_release(kube, name)
            if not contains_expected(current["spec"]["template"]["spec"]["containers"], template["spec"]["containers"]):
                raise RuntimeError("Unexpected image during rollout verification")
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
                "failure_class": HEALTHY,
                "verification": {
                    "deadlines": deadlines.as_dict(),
                    "timings": outcome.timings if outcome else {},
                    "restarts": outcome.restarts if outcome else {},
                },
            }
        except Exception as exc:
            failure = failure_record(exc, deadlines)
            try:
                failed = kube.raw(name)
            except Exception:
                failed = copy.deepcopy(before)
                failed["spec"]["template"] = template
                failed["metadata"]["annotations"]["deployment.kubernetes.io/revision"] = "unknown"
            diagnostics = kube.failure_details(name) if hasattr(kube, "failure_details") else []
            row = record_deployment(db, kube, failed, "failed", project_id)
            # The class and its evidence are kept as a receipt of this deployment row (no schema change): the
            # deployment and rollback history endpoints return it with the row.
            db.merge(OperationReceipt(id=failure_receipt_id(row.id), result=failure))
            db.commit()
            reason = f"New release failed: {failure['failure_class']}: {failure['message']} ({failure['cause']})"
            result = restore(
                kube,
                name,
                db,
                reason[:500],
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
                "cause": failure["cause"],
                "failure_class": failure["failure_class"],
                "failure": failure,
                "diagnostics": details,
            }
    finally:
        kube.release()
