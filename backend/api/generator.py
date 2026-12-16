from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session
from sqlalchemy import update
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

        claimed = db.execute(
            update(GenerationJob)
            .where(GenerationJob.id == job_id, GenerationJob.status == "running")
            .values(status="saving")
        )
        if claimed.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "Generation cancelled or interrupted")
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
        from backend.models.tables import now

        job = db.get(GenerationJob, job_id)
        # A saved project whose final attempt still has error findings is not "ready": say what blocks it.
        job.status = "review_blocked" if blocking else "completed"
        job.result_json = output
        job.message = ("Review blocked: " + generation_findings.summary(findings)) if blocking else "Ready for review"
        job.updated_at = now()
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


@router.post("/api/generation-jobs", status_code=202)
def create_job(body: GenerateRequest, request: Request, db: Session = Depends(get_db)):
    from backend.services.job_service import submit
    from backend.api.workflow import approved_scope, consume_plan

    approved_scope(body, db)
    if body.model is not None:
        from backend.services.model_service import validate_model

        validate_model(body.model)  # an unknown or unreachable model is refused before a job is queued
    # Single use: the plan is consumed in the same transaction that queues the job.
    consume_plan(db, body, request)
    return submit(body, db)


@router.get("/api/generation-jobs/{job_id}")
def get_job(job_id: str, db: Session = Depends(get_db)):
    from backend.models.tables import GenerationJob

    job = db.get(GenerationJob, job_id)
    if job is None:
        raise HTTPException(404, "Generation job not found")
    return {
        "job_id": job.id,
        "status": job.status,
        "message": job.message,
        "result": job.result_json,
        "trace_id": job.request_json.get("_trace_id"),
        **job_supervision(job),
    }


def job_supervision(job):
    from backend.core.config import settings
    from backend.models.tables import now
    from backend.services.reliability import aware

    cfg = settings()
    moment = now()
    quiet = max(0, (moment - aware(job.updated_at)).total_seconds())
    elapsed = max(0, (moment - aware(job.created_at)).total_seconds())
    watched = job.status in {"running", "saving"}
    exceeded = watched and (quiet > cfg.watchdog_job_heartbeat_seconds or elapsed > cfg.watchdog_generation_deadline_seconds)
    return {"created_at": aware(job.created_at).isoformat(), "updated_at": aware(job.updated_at).isoformat(),
            "elapsed_seconds": round(elapsed, 1), "watchdog": {
                "enabled": cfg.watchdog_enabled, "heartbeat_age_seconds": round(quiet, 1),
                "heartbeat_deadline_seconds": cfg.watchdog_job_heartbeat_seconds,
                "operation_deadline_seconds": cfg.watchdog_generation_deadline_seconds,
                "state": "Disabled" if not cfg.watchdog_enabled else "Deadline exceeded" if exceeded else "Within deadlines" if watched else "Not running"}}


@router.post("/api/generation-jobs/{job_id}/cancel")
def cancel_job(job_id: str, db: Session = Depends(get_db)):
    from backend.models.tables import GenerationJob, now

    job = db.get(GenerationJob, job_id)
    if job is None:
        raise HTTPException(404, "Generation job not found")
    db.execute(
        update(GenerationJob)
        .where(GenerationJob.id == job_id, GenerationJob.status.in_(["queued", "running"]))
        .values(
            status="cancelled", message="Cancelled; remaining inference results will be discarded", updated_at=now()
        )
    )
    db.commit()
    db.refresh(job)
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
