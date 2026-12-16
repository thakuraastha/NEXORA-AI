"""Durable direct releases: one ReleaseRequest per POST /api/deployments/{name}/release, with an optional key.

The request is claimed (status releasing, committed) after every precondition passed and before the cluster is
touched; its response is recorded when the release ends (completed or failed). With an Idempotency-Key, a repeat of
the same request returns the recorded response (Idempotent-Replayed: true) and never deploys again; a repeat while
the first is still releasing, or after a restart left it recoverable, is refused with 409; the same key with a
different request is refused with 409. The generation job that produced the project moves releasing -> completed
(healthy release) or back to awaiting_approval (failed release; its source approval still stands).
"""
import hashlib
import json

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.models.tables import GenerationJob, ReleaseRequest
from backend.services import transitions


def request_hash(name, body):
    data = {"deployment": name, **body.model_dump()}
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def find(db, workspace_id, key):
    if not key:
        return None
    return db.scalar(select(ReleaseRequest).where(ReleaseRequest.workspace_id == workspace_id,
                                                  ReleaseRequest.idempotency_key == key)
                     .execution_options(all_workspaces=True))


def replay(row, digest):
    """The recorded answer for a repeated key, or 409 when it cannot be replayed."""
    if row.request_hash != digest:
        raise HTTPException(409, "This Idempotency-Key was already used for a different release request; "
                                 "use a new key for a new release")
    if row.status == "releasing":
        raise HTTPException(409, f"Release request #{row.id} with this Idempotency-Key is still in progress; "
                                 "poll the deployment history instead of retrying")
    if row.status == "recoverable" or row.response_status is None:
        raise HTTPException(409, f"Release request #{row.id} was interrupted ({row.message}) and is not repeated "
                                 "automatically; inspect the deployment, then release again with a new key")
    return JSONResponse(status_code=row.response_status, content=row.response_json,
                        headers={"Idempotent-Replayed": "true", "X-Release-Request": str(row.id)})


def claim(db, *, name, body, project, key, digest, actor):
    """Record the release as started (committed) and move the project's generation job to releasing."""
    job = db.scalar(select(GenerationJob).where(GenerationJob.project_id == project.id,
                                                GenerationJob.status.in_(["awaiting_approval", "review_blocked",
                                                                          "recoverable"]))
                    .order_by(GenerationJob.created_at.desc()).execution_options(all_workspaces=True))
    row = ReleaseRequest(workspace_id=project.workspace_id, idempotency_key=key, request_hash=digest,
                         deployment_name=name, environment=body.environment, project_id=project.id,
                         generation_job_id=job.id if job else None, image=body.image, status="releasing",
                         actor=actor, message=f"Releasing {body.image} to {body.environment}/{name}")
    db.add(row)
    try:
        transitions.created(db, row, actor=actor, reason=row.message)
        if job is not None:
            try:  # nothing is written when the job moved meanwhile; the release is then not tracked on it
                transitions.change(db, job, "releasing", actor=actor, reason=f"release request #{row.id}",
                                   message=f"Releasing project {project.id} to {body.environment}")
            except transitions.TransitionConflict:
                row.generation_job_id = None
        db.commit()
    except IntegrityError:  # a concurrent request with the same key claimed it first
        db.rollback()
        prior = find(db, project.workspace_id, key)
        if prior is None:
            raise
        return None, replay(prior, digest)
    return row, None


def finish(db, row, outcome, status_code, payload):
    """Record the release's response and final state; the job follows it."""
    db.rollback()  # nothing half-written by the failed step is committed with the receipt
    row = db.get(ReleaseRequest, row.id, execution_options={"all_workspaces": True})
    content = jsonable_encoder(payload)
    message = (f"Released {row.image}" if outcome == "completed"
               else f"Release failed ({status_code}); see the recorded response")
    transitions.change(db, row, outcome, actor=row.actor, expected="releasing", reason=message, message=message,
                       response_status=status_code, response_json=content)
    if row.generation_job_id:
        job = db.get(GenerationJob, row.generation_job_id, execution_options={"all_workspaces": True})
        if job is not None and job.status == "releasing":
            if outcome == "completed":
                transitions.change(db, job, "completed", actor=row.actor, reason=f"release request #{row.id} healthy",
                                   message=f"Released to {row.environment} ({row.image})")
            else:
                transitions.change(db, job, "awaiting_approval", actor=row.actor,
                                   reason=f"release request #{row.id} failed ({status_code})",
                                   message="Release failed; the approved source can be released again")
    db.commit()
