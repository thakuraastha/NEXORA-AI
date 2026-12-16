"""Durable runtime validation: POST /api/projects/{id}/validate records a ValidationRun; one worker thread runs it.

queued -> running -> passed | failed | unavailable. The worker owns a process file lock (one per database, like the
generation worker). When it starts, a run left ``running`` by a previous process becomes ``recoverable`` and is
requeued once; a run interrupted a second time stays recoverable and the user requests a new validation.
Completion writes the ``runtime`` ArtifactCheck that the release gate (workflow.require_runtime) reads, in the same
transaction as the run's final state. The same loop runs the periodic lifecycle recovery sweeps.
"""
import fcntl
import logging
import threading
import time
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.core.security import content_hash
from backend.models.tables import ArtifactCheck, Project, ValidationRun, now
from backend.services import transitions

LOG = logging.getLogger("nexora.validation")
WORKER = "system:validation-worker"
MAX_ATTEMPTS = 2  # the first run plus one requeue after a restart
POLL_SECONDS = 1
SWEEP_SECONDS = 60
_lock = threading.Lock()
_started = False


def view(run):
    return {"validation_run_id": run.id, "project_id": run.project_id, "content_hash": run.content_hash,
            "run_status": run.status, "attempts": run.attempts, "message": run.message,
            "requested_by": run.requested_by, "created_at": run.created_at.isoformat() if run.created_at else None,
            "completed_at": run.completed_at.isoformat() if run.completed_at else None, "result": run.result or None}


def request(db, project, version, actor):
    """The active run for this project and hash, or a new queued one (committed). Returns (run, created)."""
    def active():
        return db.scalar(select(ValidationRun).where(ValidationRun.project_id == project.id,
                                                     ValidationRun.content_hash == version,
                                                     ValidationRun.status.in_(["queued", "running"])))

    found = active()
    if found is not None:
        return found, False
    run = ValidationRun(id=uuid.uuid4().hex, project_id=project.id, workspace_id=project.workspace_id,
                        content_hash=version, status="queued", result={}, requested_by=actor or "unknown",
                        message="Queued for isolated runtime validation")
    db.add(run)
    try:
        transitions.created(db, run, actor=actor or "unknown", reason=f"validation of {version} requested")
        db.commit()
    except IntegrityError:  # a concurrent request queued the same artifact first
        db.rollback()
        found = active()
        if found is None:
            raise
        return found, False
    return run, True


def run_one(factory, validate=None):
    """Claim and execute the oldest queued run; returns its id, or None when nothing is queued."""
    with factory() as db:
        run = db.scalar(select(ValidationRun).where(ValidationRun.status == "queued").order_by(ValidationRun.created_at))
        if run is None:
            return None
        try:
            transitions.change(db, run, "running", actor=WORKER, expected="queued", attempts=run.attempts + 1,
                               reason=f"attempt {run.attempts + 1} claimed by the validation worker",
                               message="Running in the isolated Kubernetes validation namespace")
            db.commit()
        except transitions.TransitionConflict:
            db.rollback()
            return None
        identifier = run.id
        project = db.get(Project, run.project_id, execution_options={"all_workspaces": True})
        files = dict(project.files) if project else None
        version = run.content_hash
    if files is None or content_hash(files) != version:
        result = {"status": "failed", "executor": "none",
                  "detail": "The project source changed (or was deleted) before validation started; validate the "
                            "current source"}
    else:
        try:
            result = (validate or _validate_runtime())(files)
        except ValueError as exc:
            result = {"status": "failed", "executor": "kubernetes", "detail": str(exc)[:400]}
        except Exception as exc:  # noqa: BLE001 - recorded as the run's result
            result = {"status": "unavailable", "executor": "kubernetes",
                      "detail": f"Runtime validation could not run ({type(exc).__name__}); retry it from review"}
    from backend.core.telemetry import record_runtime_validation

    record_runtime_validation(result)
    finish(factory, identifier, result)
    return identifier


def _validate_runtime():
    from backend.services.artifact_validation import validate_runtime

    return validate_runtime


def finish(factory, identifier, result):
    status = result.get("status")
    final = status if status in {"passed", "failed", "unavailable"} else "failed"
    with factory() as db:
        run = db.get(ValidationRun, identifier, execution_options={"all_workspaces": True})
        result = {**result, "validation_run_id": identifier}
        try:
            transitions.change(db, run, final, actor=WORKER, expected="running", result=result, completed_at=now(),
                               reason=f"runtime validation {status}", message=str(result.get("detail", ""))[:1000])
        except transitions.TransitionConflict:
            db.rollback()  # swept as recoverable meanwhile: the requeued attempt records the result
            return
        if db.get(Project, run.project_id, execution_options={"all_workspaces": True}) is not None:
            db.add(ArtifactCheck(id=uuid.uuid4().hex, project_id=run.project_id, content_hash=run.content_hash,
                                 kind="runtime", result=result))
        db.commit()


def recover(factory):
    """After a restart: running runs become recoverable, then are requeued once (bounded by MAX_ATTEMPTS)."""
    moved = []
    with factory() as db:
        for run in db.scalars(select(ValidationRun).where(ValidationRun.status == "running")
                              .execution_options(all_workspaces=True)):
            retry = run.attempts < MAX_ATTEMPTS
            reason = "Backend restarted while this validation ran; its result was lost" + (
                "" if retry else f". Interrupted {run.attempts} times: request a new validation")
            transitions.change(db, run, "recoverable", actor=WORKER, reason=reason, message=reason)
            if retry:
                transitions.change(db, run, "queued", actor=WORKER, reason="requeued once after a restart",
                                   message="Requeued after a backend restart")
            moved.append(run.id)
        db.commit()
    return moved


def worker_running():
    return _started


def start_worker(factory=None):
    global _started
    with _lock:
        if _started:
            return
        _started = True

    def work():
        from backend.core.database import SessionLocal
        from backend.services import lifecycle_recovery
        from backend.services.job_service import worker_lock_path

        sessions = factory or SessionLocal
        base = worker_lock_path()  # one validation worker per database, beside the generation worker's lock
        path = base.with_name(base.name.replace("worker.lock", "validation.lock"))
        handle = path.open("a")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            LOG.warning("Validation worker not started: another process owns %s", path)
            return
        recover(sessions)
        swept = 0.0
        while True:
            try:
                if time.monotonic() - swept >= SWEEP_SECONDS:
                    lifecycle_recovery.sweep(sessions)
                    swept = time.monotonic()
                if run_one(sessions) is None:
                    threading.Event().wait(POLL_SECONDS)
            except Exception:
                LOG.exception("Validation worker iteration failed; retrying")
                threading.Event().wait(2)

    def supervised():
        global _started
        try:
            work()
        finally:
            with _lock:
                _started = False

    threading.Thread(target=supervised, daemon=True, name="nexora-validation").start()
