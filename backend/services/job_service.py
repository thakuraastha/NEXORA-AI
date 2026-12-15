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
    running row it does not own as interrupted within about a second (live, 1 Dec), so the watchdog's
    heartbeat check is the backstop for a worker thread that died mid-job."""
    from sqlalchemy import update

    while not stop.wait(HEARTBEAT_SECONDS):
        try:
            with SessionLocal() as db:
                db.execute(update(GenerationJob).where(GenerationJob.id == job_id,
                                                       GenerationJob.status.in_(["running", "saving"]))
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
        # An interrupted inference is never replayed automatically.
        with SessionLocal() as db:
            for job in db.scalars(select(GenerationJob).where(GenerationJob.status.in_(["running", "saving"]))):
                job.status = "interrupted"
                job.message = "Server restarted. Submit a new generation after reviewing existing projects."
            db.commit()
        while True:
            try:
                identifier = None
                with SessionLocal() as db:
                    # Only this worker holds the process lock; any leftover running row
                    # here belongs to a previous failed iteration, never a live inference.
                    for stale in db.scalars(
                        select(GenerationJob).where(GenerationJob.status.in_(["running", "saving"]))
                    ):
                        stale.status = "interrupted"
                        stale.message = "Worker interrupted; inspect projects before submitting again"
                    db.commit()
                    job = db.scalar(
                        select(GenerationJob).where(GenerationJob.status == "queued").order_by(GenerationJob.created_at)
                    )
                    if job:
                        identifier = job.id
                        job.status = "running"
                        job.message = "Generating and validating source"
                        job.updated_at = now()
                        try:
                            body = GenerateRequest(**job.request_json)
                        except (ValueError, TypeError):
                            job.status = "failed"
                            job.message = "Stored generation request is invalid; submit a corrected request"
                            job.updated_at = now()
                            db.commit()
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
                            if job.status != "cancelled":
                                job.status = "failed"
                                job.message = failure_message(exc)
                                job.updated_at = now()
                                db.commit()
                else:
                    threading.Event().wait(1)
            except Exception:
                logging.getLogger("nexora.jobs").exception(
                    "Generation worker iteration failed; retrying database access"
                )
                threading.Event().wait(2)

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
QUEUE_STATUSES = ("queued", "running")


def queue_depth(db):
    """Queued and running generation jobs across every workspace (one worker serves them all)."""
    rows = db.execute(
        select(GenerationJob.status, func.count())
        .where(GenerationJob.status.in_(QUEUE_STATUSES))
        .group_by(GenerationJob.status)
        .execution_options(all_workspaces=True)
    )
    counts = dict(rows.all())
    return {status: counts.get(status, 0) for status in QUEUE_STATUSES}


def submit(body, db):
    if len(list(db.scalars(select(GenerationJob).where(GenerationJob.status.in_(QUEUE_STATUSES))))) >= QUEUE_LIMIT:
        raise HTTPException(429, "Generation queue is full; try again later")
    job = GenerationJob(
        id=uuid.uuid4().hex,
        request_json={
            **body.model_dump(),
            "_trace_id": request_id.get(),
        },
        result_json=None,
    )
    db.add(job)
    db.commit()
    return {"job_id": job.id, "status": job.status}
