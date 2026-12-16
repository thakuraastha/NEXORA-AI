"""Single local generation worker. Cancellation prevents committing results; it cannot interrupt Ollama inference."""

import threading
import fcntl
import logging
import uuid
from backend.core.telemetry import request_id
from sqlalchemy import func, select
from fastapi import HTTPException
from backend.core.database import SessionLocal
from backend.core.config import ROOT
from backend.models.tables import GenerationJob, now
from backend.schemas.requests import GenerateRequest

_lock = threading.Lock()
_started = False
log = logging.getLogger("nexora.jobs")
WORKER = "system:generation-worker"
# Generation states a live worker owns; "saving" is the pre-0013 name of validating.
IN_FLIGHT = ("running", "validating", "saving")
RETRY_SECONDS = 2  # pause after a failed iteration (for example "database is locked") before retrying
MAX_REQUEUES = 2  # a recoverable job can be requeued by its user at most this many times


def interrupt_in_flight(db, reason):
    """Move every in-flight job to recoverable with a transition row; the inference is never replayed automatically."""
    from backend.services import transitions

    for job in db.scalars(select(GenerationJob).where(GenerationJob.status.in_(IN_FLIGHT))):
        try:
            transitions.change(db, job, "recoverable", actor=WORKER, reason=reason, message=reason)
        except transitions.TransitionConflict:
            continue  # finished or cancelled meanwhile
    db.commit()


def failure_message(exc):
    """A redacted, actionable reason for a failed job; unknown errors stay generic."""
    import httpx
    from fastapi import HTTPException
    from backend.core.security import redact

    if isinstance(exc, HTTPException):
        return redact(str(exc.detail))[:400]
    if isinstance(exc, ValueError):
        return redact(str(exc))[:400]
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return "The model did not finish within OLLAMA_TIMEOUT_SECONDS. Narrow the scope or use a faster model profile."
    if isinstance(exc, (httpx.ConnectError, ConnectionError)):
        return "Ollama could not be reached. Start local models, then retry."
    if "repeat limit" in str(exc).lower():
        return "The model got stuck repeating output and Ollama stopped it. Regenerate, narrow the scope or choose a larger model."
    return f"Generation failed ({type(exc).__name__}). Check model availability or refine the prompt."


def worker_lock_path():
    """One worker per database: the lock lives beside a SQLite file, not in a shared checkout folder."""
    from pathlib import Path
    from backend.core.database import engine

    database = engine.url.database if engine.dialect.name == "sqlite" else None
    if database and database != ":memory:":
        path = Path(database)
        return path.with_name(path.name + ".worker.lock")
    return ROOT / "data/generation-worker.lock"


HEARTBEAT_SECONDS = 30


def heartbeat(job_id, stop):
    """While a generation runs, refresh its updated_at so the watchdog can tell a live worker from a dead one.

    This proves the process is alive, not that inference progresses: a hung model call is bounded by
    ollama_timeout_seconds and the watchdog's generation deadline instead. An idle worker marks any
    in-flight row it does not own as recoverable within about a second (live, 1 Dec), so the watchdog's
    heartbeat check is the backstop for a worker thread that died mid-job."""
    from sqlalchemy import update

    while not stop.wait(HEARTBEAT_SECONDS):
        try:
            with SessionLocal() as db:
                db.execute(update(GenerationJob).where(GenerationJob.id == job_id,
                                                       GenerationJob.status.in_(IN_FLIGHT))
                           .values(updated_at=now()))
                db.commit()
        except Exception:
            logging.getLogger("nexora.jobs").warning("Generation heartbeat could not be written for %s", job_id)


def worker_running():
    return _started


def start_worker():
    global _started
    with _lock:
        if _started:
            return
        _started = True

    def work():
        worker_lock = worker_lock_path().open("a")
        try:
            fcntl.flock(worker_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            worker_lock.close()
            log.warning("Generation worker not started: another process already owns %s", worker_lock_path())
            return
        # Keep this descriptor alive for the worker lifetime.
        # An interrupted inference is never replayed automatically: the job becomes recoverable.
        from backend.services import transitions

        with SessionLocal() as db:
            interrupt_in_flight(db, "Backend restarted before this generation finished; nothing was saved. "
                                    "Retry it, or submit a new plan after reviewing existing projects.")
        while True:
            try:
                identifier = None
                with SessionLocal() as db:
                    # Only this worker holds the process lock; any leftover in-flight row
                    # here belongs to a previous failed iteration, never a live inference.
                    interrupt_in_flight(db, "Worker iteration failed before this generation finished; nothing was "
                                            "saved. Retry it, or inspect projects before submitting again.")
                    job = db.scalar(
                        select(GenerationJob).where(GenerationJob.status == "queued").order_by(GenerationJob.created_at)
                    )
                    if job:
                        identifier = job.id
                        try:
                            body = GenerateRequest(**job.request_json)
                        except (ValueError, TypeError):
                            message = "Stored generation request is invalid; submit a corrected request"
                            transitions.change(db, job, "failed", actor=WORKER, reason=message, message=message)
                            db.commit()
                            continue
                        try:
                            transitions.change(db, job, "running", actor=WORKER, expected="queued",
                                               reason="claimed by the generation worker",
                                               message="Generating and validating source")
                        except transitions.TransitionConflict:
                            db.rollback()  # cancelled between the read and the claim
                            continue
                        trace = job.request_json.get("_trace_id", job.id)
                        db.commit()
                if identifier:
                    try:
                        from backend.api.generator import generation
                        from backend.core.telemetry import operation

                        request_id.set(trace)
                        beating = threading.Event()
                        threading.Thread(target=heartbeat, args=(identifier, beating), daemon=True,
                                         name="nexora-generation-heartbeat").start()
                        try:
                            with SessionLocal() as db:
                                with operation("generation_job"):
                                    # Cancellation is checked before the generation transaction commits.
                                    generation(body, db, job_id=identifier)
                        finally:
                            beating.set()
                    except Exception as exc:
                        logging.getLogger("nexora.jobs").warning(
                            "Generation job failed: %s (%s)", identifier, type(exc).__name__
                        )
                        with SessionLocal() as db:
                            job = db.get(GenerationJob, identifier)
                            message = failure_message(exc)
                            try:  # a cancelled (or otherwise finished) job keeps its state
                                transitions.change(db, job, "failed", actor=WORKER, expected=IN_FLIGHT,
                                                   reason=message, message=message)
                                db.commit()
                            except transitions.TransitionConflict:
                                db.rollback()
                else:
                    threading.Event().wait(1)
            except Exception:
                logging.getLogger("nexora.jobs").exception(
                    "Generation worker iteration failed; retrying database access"
                )
                threading.Event().wait(RETRY_SECONDS)

    def supervised_work():
        global _started
        try:
            work()
        finally:
            with _lock:
                _started = False

    threading.Thread(target=supervised_work, daemon=True, name="nexora-generation").start()


# A workspace may hold this many queued or running generation jobs; the next request is answered 429.
QUEUE_LIMIT = 5
QUEUE_STATUSES = ("queued", *IN_FLIGHT)


def queue_depth(db):
    """Queued and in-flight generation jobs across every workspace (one worker serves them all)."""
    rows = db.execute(
        select(GenerationJob.status, func.count())
        .where(GenerationJob.status.in_(QUEUE_STATUSES))
        .group_by(GenerationJob.status)
        .execution_options(all_workspaces=True)
    )
    counts = dict(rows.all())
    return {status: counts.get(status, 0) for status in QUEUE_STATUSES}


def request_hash(body):
    import hashlib
    import json

    return hashlib.sha256(json.dumps(body.model_dump(), sort_keys=True, default=str).encode()).hexdigest()


def find_submission(db, key, body):
    """The job an earlier request with this Idempotency-Key created (None if none); 409 if its request differed."""
    if not key:
        return None
    job = db.scalar(select(GenerationJob).where(GenerationJob.idempotency_key == key))
    if job is None:
        return None
    if job.request_hash != request_hash(body):
        raise HTTPException(409, "This Idempotency-Key was already used for a different generation request; "
                                 "use a new key for a new request")
    return job


def submit(body, db, idempotency_key=None, actor="unknown"):
    from sqlalchemy.exc import IntegrityError
    from backend.services import transitions

    if len(list(db.scalars(select(GenerationJob).where(GenerationJob.status.in_(QUEUE_STATUSES))))) >= QUEUE_LIMIT:
        raise HTTPException(429, "Generation queue is full; try again later")
    job = GenerationJob(
        id=uuid.uuid4().hex,
        status="queued",
        request_json={
            **body.model_dump(),
            "_trace_id": request_id.get(),
        },
        result_json=None,
        idempotency_key=idempotency_key,
        request_hash=request_hash(body),
    )
    db.add(job)
    try:
        transitions.created(db, job, actor=actor, reason="submitted with an approved scope plan")
        db.commit()
    except IntegrityError as exc:  # the same Idempotency-Key was used by a concurrent request
        db.rollback()
        raise HTTPException(409, "This Idempotency-Key is already in use") from exc
    return {"job_id": job.id, "status": job.status}
