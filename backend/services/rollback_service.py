import copy
import json
import time
from fastapi import HTTPException
from backend.core.config import settings
from backend.services.kubernetes_service import healthy, progress_deadline_exceeded
from backend.models.tables import Deployment, OperationReceipt, RollbackEvent
from backend.core.telemetry import operation, OUTCOMES
from backend.services.environments import PRODUCTION, environment, running_digest
from backend.services.rollout_classifier import (
    HEALTH_CHECK_FAILURE, HEALTHY, INFRASTRUCTURE_FAILURE, MESSAGES, READINESS_PROBE_FAILURE, Classification,
)
from backend.services.rollout_verification import deadlines_for, verify_rollout
from backend.services import fencing, outcome_journal
from backend.services.fencing import FencedOut, Superseded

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


def keep_alive(kube):
    """Renew the operation Lease during a long verification (a fake cluster without leases has nothing to do)."""
    if hasattr(kube, "keep_alive"):
        kube.keep_alive()


class _KeepAlive:
    """The controller as the verifier sees it: every observation first keeps this operation's Lease alive, so a
    verification longer than a third of the Lease never lets it lapse, and a lost Lease ends it (FencedOut)."""

    def __init__(self, kube):
        self._kube = kube

    def __getattr__(self, item):
        return getattr(self._kube, item)

    def rollout_snapshot(self, name):
        self._kube.keep_alive()
        return self._kube.rollout_snapshot(name)


def wait_healthy(kube, name):
    """Wait until the Deployment is healthy, or fail after its rollout timeout.

    Kubernetes' ProgressDeadlineExceeded condition is not a reason to stop early: after a failed rollout is
    restored it can stay on the Deployment (with a fresh timestamp, since the restore follows the deadline within
    seconds) while the failed pod terminates, and stopping on it failed healthy restores (live trials, 16 Dec).
    A rollout that is really stuck still fails here at the timeout, and the message says whether it had stalled."""
    deadline = time.monotonic() + getattr(kube, "rollout_timeout", settings().rollout_timeout)
    current = {}
    while time.monotonic() < deadline:
        keep_alive(kube)
        current = kube.raw(name)
        if healthy(current):
            return current
        time.sleep(2)
    if progress_deadline_exceeded(current):
        raise TimeoutError("Kubernetes progress deadline exceeded")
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
    observed = _KeepAlive(kube) if hasattr(kube, "keep_alive") else kube
    outcome = verify_rollout(observed, name, deadlines_for(kube), smoke=kube.smoke)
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
    row = Deployment(**deployment_fields(kube, data, status, project_id, image_digest))
    db.add(row)
    db.commit()
    return row


def deployment_fields(kube, data, status, project_id=None, image_digest=""):
    return {
        "project_id": project_id,
        "namespace": kube.namespace,
        "environment": getattr(kube, "environment", PRODUCTION),
        "deployment_name": data["metadata"]["name"],
        "image_reference": data["spec"]["template"]["spec"]["containers"][0]["image"],
        "image_digest": image_digest,
        "revision": (data["metadata"].get("annotations") or {}).get("deployment.kubernetes.io/revision", ""),
        "status": status,
    }


def begin_operation(kube):
    import uuid

    kube._operation_key = uuid.uuid4().hex


def operation_key(kube, step):
    """Idempotency key of one outcome of this operation (stored as an OperationReceipt with its row)."""
    if not getattr(kube, "_operation_key", None):
        begin_operation(kube)
    return f"release-outcome:{kube._operation_key}:{step}"


def record_durably(db, kube, data, status, project_id=None, image_digest="", step="release", receipts=None,
                   attempts=3, sleep=None):
    """Record a deployments row, retrying a failing database. Returns (row id, None) or, when the database keeps
    refusing, (None, journal entry): the outcome is then journaled and written later by the recovery sweep. Never
    raises for a database error, so a recording problem can never change what happens to the release.
    `receipts` maps receipt ids ("{id}" is replaced by the row id) to results stored in the same transaction."""
    from datetime import datetime, timezone

    sleep = sleep or time.sleep
    fields = deployment_fields(kube, data, status, project_id, image_digest)
    key = operation_key(kube, step)
    for attempt in range(attempts):
        try:
            done = db.get(OperationReceipt, key)
            if done is not None:  # an earlier attempt committed although it reported an error
                return done.result["deployment_id"], None
            row = Deployment(**fields)
            db.add(row)
            db.flush()
            row_id = row.id
            for receipt_id, result in (receipts or {}).items():
                db.merge(OperationReceipt(id=receipt_id.replace("{id}", str(row_id)), result=result))
            db.merge(OperationReceipt(id=key, result={"deployment_id": row_id}))
            db.commit()
            return row_id, None
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass
            if attempt + 1 < attempts:
                sleep(0.5 * 2 ** attempt)
    fields["deployed_at"] = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    entry = {"kind": "deployment", "key": key, "row": fields, "receipts": receipts or {}}
    try:
        stored = outcome_journal.append(entry)
    except OSError as exc:
        stored = {**entry, "journal_error": type(exc).__name__}
    OUTCOMES.labels("outcome_record", "journaled").inc()
    return None, stored


def _db_step(db, action, attempts=3, sleep=None):
    """Run a small database write with retries; returns its value, or None if the database kept refusing."""
    sleep = sleep or time.sleep
    for attempt in range(attempts):
        try:
            value = action()
            db.commit()
            return value
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass
            if attempt + 1 < attempts:
                sleep(0.5 * 2 ** attempt)
    return None


def is_fenced(kube):
    return hasattr(kube, "claim_fence")


def claim(kube, name):
    """Take this operation's fence token on `name` (no-op for a controller without fencing)."""
    if is_fenced(kube):
        try:
            kube.claim_fence(name)
        except FencedOut as exc:
            OUTCOMES.labels("release", fencing.FENCED_OUT).inc()
            raise HTTPException(409, f"Refused before any change ({fencing.FENCED_OUT}): {exc}") from exc


def write(kube, name, body, generation=None):
    """A fenced write: renews the Lease, and applies only while this operation's token (and `generation`, when
    given) is still on the Deployment. Returns the generation the write produced."""
    if is_fenced(kube):
        written = kube.patch(name, body, fence={"generation": generation})
    else:
        written = kube.patch(name, body)
    found = (written or {}).get("metadata", {}).get("generation") if isinstance(written, dict) else None
    return found if found is not None else kube.raw(name)["metadata"].get("generation")


def restore(kube, name, db, reason, previous, failed, deployment_id=None, generation=None):
    """Put `previous` back and verify it with the rollout verifier. Outcomes (rollback_events.status):
    recovered, rollback_failed, superseded_by_newer_deployment (the Deployment changed after this operation's
    own write; nothing is overwritten) and fenced_out (another operation owns the Deployment now)."""
    event_holder = {}

    def start():
        event = RollbackEvent(deployment_id=deployment_id, deployment_name=name, failed_revision=failed, reason=reason,
                              status=fencing.ATTEMPTING)
        db.add(event)
        db.flush()
        event_holder["id"] = event.id
        return event.id

    # The cluster comes first: a database that refuses the "attempting" row does not stop the restore.
    _db_step(db, start)
    status, restored, detail, recovered = fencing.ROLLBACK_FAILED, "", "", None
    try:
        # JSON Patch replaces the complete pod template, preserving its trusted probes/resources.
        restored_generation = write(kube, name, {"spec": {"template": previous}}, generation)
        recovered, _ = verify_release(kube, name)
        if is_fenced(kube) and recovered["metadata"].get("generation") != restored_generation:
            raise Superseded(f"the Deployment moved to generation {recovered['metadata'].get('generation')} while "
                             f"the restore of generation {restored_generation} was being verified")
        if not contains_expected(recovered["spec"]["template"]["spec"]["containers"], previous["spec"]["containers"]):
            raise RuntimeError("Recovered containers differ from the reviewed previous template")
        status = fencing.RECOVERED
        restored = (recovered["metadata"].get("annotations") or {}).get("deployment.kubernetes.io/revision", "")
    except (FencedOut, Superseded) as exc:
        status, detail = exc.outcome, f"; recovery stopped: {exc.outcome}: {str(exc)[:200]}"
    except RolloutRejected as exc:
        evidence = " | ".join(str(line) for line in (exc.outcome.classification.evidence or [])[:3])
        detail = f"; recovery verification failed: {exc.outcome.classification.failure_class}" + \
            (f" ({evidence[:400]})" if evidence else "")
    except Exception as exc:
        detail = f"; recovery verification failed: {type(exc).__name__}"
    OUTCOMES.labels("recovery", status).inc()
    final = {"status": status, "restored_revision": restored, "reason": (reason + detail)[:2000]}

    def finish():
        event = db.get(RollbackEvent, event_holder["id"]) if event_holder.get("id") else None
        if event is None:
            event = RollbackEvent(deployment_id=deployment_id, deployment_name=name, failed_revision=failed, **final)
            db.add(event)
        else:
            for key, value in final.items():
                setattr(event, key, value)
        db.flush()
        return event.id

    event_id = _db_step(db, finish)
    if event_id is None:
        entry = {"kind": "rollback_event", "key": operation_key(kube, "rollback-event"), "id": event_holder.get("id"),
                 "event": {"deployment_id": deployment_id, "deployment_name": name, "failed_revision": failed, **final}}
        try:
            outcome_journal.append(entry)
        except OSError:
            pass
    if status == fencing.RECOVERED:
        record_durably(db, kube, recovered, "recovered", step="recovered")
    return {"rollback_event_id": event_id or event_holder.get("id"), "status": status, "restored_revision": restored}


@operation("rollback")
def rollback(kube, name, db, reason):
    kube.acquire(name)
    begin_operation(kube)
    try:
        current = kube.raw(name)
        annotations = current["metadata"].get("annotations") or {}
        saved = annotations.get(HEALTHY_TEMPLATE)
        if not saved:
            raise HTTPException(409, "No verified previous healthy template is recorded")
        claim(kube, name)
        # Restore only over the Deployment as it was read under the lock: a change after the read supersedes us.
        return restore(
            kube, name, db, reason, json.loads(saved), annotations.get("deployment.kubernetes.io/revision", ""),
            generation=current["metadata"].get("generation"),
        )
    finally:
        kube.release()


@operation("deployment")
def deploy(kube, name, image, db, project_id=None, expected_digest=""):
    """Release `image` to the environment `kube` targets. A production promotion passes the digest
    staging verified; a rollout whose pods resolve any other digest fails and is recovered.

    Every write is fenced (see fencing.py). Once the verifier has accepted the release, nothing that happens
    while recording it can roll it back: a database failure is retried and then journaled."""
    target = environment(getattr(kube, "environment", PRODUCTION))
    kube.acquire(name)
    begin_operation(kube)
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
        claim(kube, name)
        previous = before["spec"]["template"]
        annotations = {
            HEALTHY_TEMPLATE: json.dumps(previous),
            HEALTHY_REVISION: (before["metadata"].get("annotations") or {}).get("deployment.kubernetes.io/revision", ""),
        }
        try:
            # Applies only to the Deployment that was read and judged healthy above (its generation).
            generation = write(
                kube,
                name,
                {
                    "metadata": {"annotations": annotations},
                    "spec": {
                        "template": template,
                        "strategy": {"type": "RollingUpdate", "rollingUpdate": {"maxUnavailable": 0, "maxSurge": 1}},
                        "replicas": target.replicas,
                    },
                },
                before["metadata"].get("generation"),
            )
        except (FencedOut, Superseded) as exc:
            OUTCOMES.labels("release", exc.outcome).inc()
            raise HTTPException(409, f"Release refused before any change ({exc.outcome}): {exc}") from exc
        deadlines = deadlines_for(kube)
        try:
            current, outcome = verify_release(kube, name)
            if not contains_expected(current["spec"]["template"]["spec"]["containers"], template["spec"]["containers"]):
                raise RuntimeError("Unexpected image during rollout verification")
            digest = running_digest(kube, name, image)
            if expected_digest and digest != expected_digest:
                raise RuntimeError("Running image digest differs from the digest verified in staging")
        except FencedOut as exc:
            return fenced_out(kube, db, name, image, target, project_id, exc)
        except Exception as exc:
            return rejected(kube, db, name, image, target, project_id, exc, deadlines, before, template, previous,
                            generation)
        # Accepted. From here on a failure can only be a failure to record, never a reason to roll back.
        OUTCOMES.labels("release", "healthy").inc()
        row_id, journaled = record_durably(db, kube, current, "healthy", project_id, digest)
        result = {
            "status": "healthy",
            "deployment_id": row_id,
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
        if journaled is not None:
            result["record"] = {"status": "pending", "detail": "the database refused the outcome; it is journaled "
                                                               "and recorded by the recovery sweep"}
        return result
    finally:
        kube.release()


def fenced_out(kube, db, name, image, target, project_id, exc):
    """This operation lost the lock while verifying its release: another operation owns the Deployment, so this
    one neither judges nor restores it."""
    OUTCOMES.labels("release", fencing.FENCED_OUT).inc()
    try:
        current = kube.raw(name)
    except Exception:
        current = None
    if current is not None:
        record_durably(db, kube, current, fencing.FENCED_OUT, project_id, step="fenced")
    return {"status": fencing.FENCED_OUT, "environment": target.name, "image": image,
            "detail": f"another operation owns the Deployment now; nothing was restored: {str(exc)[:300]}"}


def rejected(kube, db, name, image, target, project_id, exc, deadlines, before, template, previous, generation):
    failure = failure_record(exc, deadlines)
    try:
        failed = kube.raw(name)
    except Exception:
        failed = copy.deepcopy(before)
        failed["spec"]["template"] = template
        failed["metadata"]["annotations"]["deployment.kubernetes.io/revision"] = "unknown"
    diagnostics = kube.failure_details(name) if hasattr(kube, "failure_details") else []
    # The class and its evidence are kept as a receipt of this deployment row (no schema change): the
    # deployment and rollback history endpoints return it with the row. A database failure here must not stop
    # the restore: the row is journaled and the cluster is recovered regardless.
    row_id, _ = record_durably(db, kube, failed, "failed", project_id, step="failed",
                               receipts={failure_receipt_id("{id}"): failure})
    reason = f"New release failed: {failure['failure_class']}: {failure['message']} ({failure['cause']})"
    result = restore(
        kube,
        name,
        db,
        reason[:500],
        previous,
        (failed["metadata"].get("annotations") or {}).get("deployment.kubernetes.io/revision", ""),
        row_id,
        generation,
    )
    OUTCOMES.labels("release", "deployment_failed").inc()
    return {
        "status": "deployment_failed",
        "environment": target.name,
        "image": image,
        "recovery": result,
        "cause": failure["cause"],
        "failure_class": failure["failure_class"],
        "failure": failure,
        "diagnostics": diagnostics,
    }
