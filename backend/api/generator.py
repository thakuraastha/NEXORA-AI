from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from sqlalchemy.orm import Session
from backend.core.database import get_db
from backend.models.tables import Project
from backend.schemas.requests import GenerateRequest
from backend.services.generator_service import generate
from backend.core.security import content_hash

router = APIRouter(tags=["Generation"])


@router.get("/api/models")
def models():
    from backend.services.model_service import installed_models

    return installed_models()


def generation(body: GenerateRequest, db, job_id=None):
    try:
        from backend.api.workflow import approved_scope

        if body.model is not None:
            from backend.services.model_service import validate_model

            validate_model(body.model)
        scope = approved_scope(body, db, consumed=True)
        options = {"model_name": body.model, "scope": scope, "strategy": body.strategy}
        result = generate(body.prompt, body.template, **options)
    except HTTPException:
        raise
    except ValueError:
        raise
    except Exception as exc:
        if "repeat limit" in str(exc).lower():
            # Ollama stopped a looping model: a model-quality outcome, not an outage.
            raise HTTPException(
                422,
                "The model got stuck repeating output and Ollama stopped it. Regenerate, narrow the scope or choose a larger model.",
            ) from exc
        raise HTTPException(
            503, f"LLM generation unavailable ({type(exc).__name__}); check Ollama/model configuration"
        ) from exc
    if job_id:
        from backend.models.tables import GenerationJob
        from backend.services import transitions
        from backend.services.job_service import WORKER

        # Claim the result: cancellation wins until here; from now on the job saves in this one transaction.
        try:
            transitions.change(db, db.get(GenerationJob, job_id), "validating", actor=WORKER, expected="running",
                               reason="inference finished; collecting findings and saving the project",
                               message="Validating and saving the generated source")
        except (transitions.TransitionConflict, transitions.IllegalTransition) as exc:
            db.rollback()
            raise HTTPException(409, "Generation cancelled or interrupted") from exc
    p = Project(name=body.project_name, prompt=body.prompt, template=body.template, files=result["files"])
    db.add(p)
    db.flush()
    from backend.models.tables import ArtifactCheck
    from backend.services import generation_findings
    import uuid

    db.add(
        ArtifactCheck(
            id=uuid.uuid4().hex,
            project_id=p.id,
            content_hash=content_hash(p.files),
            kind="generation",
            result={key: result.get(key) for key in ["scope", "timing", "model_used", "generation_mode"]},
        )
    )
    # Every finding of the final attempt is kept with the exact source it describes; approval reads them.
    findings = result.get("findings")
    if findings is None:
        findings = generation_findings.collect(dict(p.files), scope)
    generation_findings.record(db, p, findings, "generation")
    blocking = generation_findings.errors(findings)
    output = {"project_id": p.id, **result, "findings": findings, "review_blocked": bool(blocking),
              "file_list": list(p.files), "content_hash": content_hash(p.files)}
    if job_id:
        job = db.get(GenerationJob, job_id)
        # A saved project whose final attempt still has error findings is not "ready": say what blocks it.
        message = (("Review blocked: " + generation_findings.summary(findings)) if blocking
                   else "Saved; ready for review, operator approval and release")
        transitions.change(db, job, "review_blocked" if blocking else "awaiting_approval", actor=WORKER,
                           expected="validating", reason=message, message=message, result_json=output,
                           project_id=p.id)
    db.commit()
    # Project review immediately includes a durable static scan of this saved version.
    from backend.api.deadcode import create_scan
    from backend.schemas.deadcode import ScanRequest

    try:
        create_scan(ScanRequest(mode="project", project_id=p.id, public_api=False), db)
    except HTTPException:
        # A full scan queue does not discard a successfully generated project.
        pass
    return output


@router.post("/api/generate", status_code=410, deprecated=True)
def legacy_generation():
    """Retired: synchronous generation bypassed the durable job, its cancellation and the single-use plan."""
    raise HTTPException(
        410,
        "POST /api/generate is retired. Create and approve a scope plan (POST /api/generation-plans, "
        "/api/generation-plans/manual), submit it with POST /api/generation-jobs and poll "
        "GET /api/generation-jobs/{job_id}.",
    )


IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=200,
                                              pattern=r"^[A-Za-z0-9._:-]+$")]


def actor_of(request):
    return getattr(request.state, "actor", None) or "unknown"


@router.post("/api/generation-jobs", status_code=202)
def create_job(body: GenerateRequest, request: Request, response: Response, db: Session = Depends(get_db),
               idempotency_key: IdempotencyKey = None):
    """Queue a generation. With an Idempotency-Key header a repeat of the same request returns the job the first
    one created (Idempotent-Replayed: true) instead of a 409 for the consumed plan; the same key with a different
    request is refused (409). Without a key every request is a new submission, as before."""
    from backend.services.job_service import find_submission, submit
    from backend.api.workflow import approved_scope, consume_plan

    def replay(job):
        response.headers["Idempotent-Replayed"] = "true"
        return {"job_id": job.id, "status": job.status}

    prior = find_submission(db, idempotency_key, body)
    if prior is not None:
        return replay(prior)
    approved_scope(body, db)
    if body.model is not None:
        from backend.services.model_service import validate_model

        validate_model(body.model)  # an unknown or unreachable model is refused before a job is queued
    try:
        # Single use: the plan is consumed in the same transaction that queues the job.
        consume_plan(db, body, request)
        return submit(body, db, idempotency_key=idempotency_key, actor=actor_of(request))
    except HTTPException as exc:
        if not idempotency_key or exc.status_code != 409:
            raise
        # A concurrent request with the same key won the plan or the key: answer with its job.
        db.rollback()
        prior = find_submission(db, idempotency_key, body)
        if prior is None:
            raise
        return replay(prior)


@router.get("/api/generation-jobs/{job_id}")
def get_job(job_id: str, db: Session = Depends(get_db)):
    from backend.models.tables import GenerationJob

    from backend.services import transitions

    job = db.get(GenerationJob, job_id)
    if job is None:
        raise HTTPException(404, "Generation job not found")
    return {
        "job_id": job.id,
        "status": job.status,
        "message": job.message,
        "result": job.result_json,
        "trace_id": job.request_json.get("_trace_id"),
        "project_id": job.project_id,
        **job_supervision(job),
        "transitions": [transitions.view(row) for row in transitions.history(db, "generation_job", job.id)],
    }


def job_supervision(job):
    from backend.core.config import settings
    from backend.models.tables import now
    from backend.services.reliability import aware

    cfg = settings()
    moment = now()
    quiet = max(0, (moment - aware(job.updated_at)).total_seconds())
    elapsed = max(0, (moment - aware(job.created_at)).total_seconds())
    watched = job.status in {"running", "validating", "saving"}
    exceeded = watched and (quiet > cfg.watchdog_job_heartbeat_seconds or elapsed > cfg.watchdog_generation_deadline_seconds)
    return {"created_at": aware(job.created_at).isoformat(), "updated_at": aware(job.updated_at).isoformat(),
            "elapsed_seconds": round(elapsed, 1), "watchdog": {
                "enabled": cfg.watchdog_enabled, "heartbeat_age_seconds": round(quiet, 1),
                "heartbeat_deadline_seconds": cfg.watchdog_job_heartbeat_seconds,
                "operation_deadline_seconds": cfg.watchdog_generation_deadline_seconds,
                "state": "Disabled" if not cfg.watchdog_enabled else "Deadline exceeded" if exceeded else "Within deadlines" if watched else "Not running"}}


@router.post("/api/generation-jobs/{job_id}/cancel")
def cancel_job(job_id: str, request: Request, db: Session = Depends(get_db)):
    from backend.models.tables import GenerationJob
    from backend.services import transitions

    job = db.get(GenerationJob, job_id)
    if job is None:
        raise HTTPException(404, "Generation job not found")
    message = "Cancelled; remaining inference results will be discarded"
    try:  # only a queued or running job can be cancelled; any other state is answered as it is
        transitions.change(db, job, "cancelled", actor=actor_of(request), expected={"queued", "running"},
                           reason="cancelled by the user", message=message)
        db.commit()
    except transitions.TransitionConflict:
        db.rollback()
    db.refresh(job)
    return {"job_id": job.id, "status": job.status}


@router.post("/api/generation-jobs/{job_id}/retry")
def retry_job(job_id: str, request: Request, db: Session = Depends(get_db)):
    """Requeue a generation a restart interrupted (recoverable, nothing saved). Bounded: at most MAX_REQUEUES times.

    The consumed scope plan stays the job's authority; no second plan approval or second job is created."""
    from sqlalchemy import func, select

    from backend.models.tables import GenerationJob, StateTransition
    from backend.services import transitions
    from backend.services.job_service import MAX_REQUEUES

    job = db.get(GenerationJob, job_id)
    if job is None:
        raise HTTPException(404, "Generation job not found")
    if job.status not in {"recoverable", "interrupted"} or job.project_id is not None:
        raise HTTPException(409, f"Job is {job.status}; only a generation interrupted before saving can be retried")
    retries = db.scalar(select(func.count()).select_from(StateTransition).where(
        StateTransition.entity_type == "generation_job", StateTransition.entity_id == job.id,
        StateTransition.to_state == "queued", StateTransition.from_state.in_(["recoverable", "interrupted"])))
    if retries >= MAX_REQUEUES:
        raise HTTPException(409, f"Job was already retried {retries} times; submit a new scope plan instead")
    try:
        transitions.change(db, job, "queued", actor=actor_of(request), expected={"recoverable", "interrupted"},
                           reason=f"retry {retries + 1} of {MAX_REQUEUES} requested by the user", message="Queued again")
    except transitions.TransitionConflict as exc:
        db.rollback()
        raise HTTPException(409, "Job changed meanwhile; reload it") from exc
    db.commit()
    return {"job_id": job.id, "status": job.status}


@router.get("/api/generation-capabilities")
def capabilities():
    from backend.services.generator_service import PROFILES

    return {
        "profiles": PROFILES,
        "strategies": {
            "starter": "the profile's trusted starter, unchanged (no model call)",
            "custom": "the local model rewrites the starter against an approved scope",
        },
        "domain_scope": "Prompts can describe different application domains; generated behavior remains subject to scope review and independent validation.",
        "unavailable_profiles": [
            "Native iOS/Android",
            "React/Next.js build toolchains",
            "Java/.NET/Go/Rust services",
            "Arbitrary dependency installation",
        ],
        "limits": "No system guarantees a correct running app for every prompt. Unsupported runtime requirements must be disclosed rather than silently translated to another stack.",
    }
