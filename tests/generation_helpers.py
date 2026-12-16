"""Generate a project the way the UI does: approved plan -> generation job -> the worker's generation() call.

POST /api/generate is retired (410). Tests that only need a generated project call generate(); it returns an
object with status_code (201 when a project was saved, else the refusing status) and json() like a response.
"""

from contextlib import contextmanager
from types import SimpleNamespace

from fastapi import HTTPException

AUTH = {"Authorization": "Bearer test-secret"}
PLAN_FIELDS = {"project_name", "prompt", "template", "model", "strategy"}


def _response(status, body):
    return SimpleNamespace(status_code=status, json=lambda: body, text=str(body))


def plan(client, request, headers=AUTH):
    """An approved request: a starter plan (no model call) unless the request already names a plan."""
    if request.get("plan_id"):
        return {"scope_approved": True, **request}
    request = {"strategy": "starter", **request}
    response = client.post("/api/generation-plans", json={k: v for k, v in request.items() if k in PLAN_FIELDS},
                           headers=headers)
    if response.status_code != 201:
        return response
    return {**request, "plan_id": response.json()["plan_id"], "scope_approved": True}


def generate(client, request, headers=AUTH):
    """Plan if needed, submit a job and run it in-process as the worker would."""
    from backend.api.generator import generation
    from backend.core.database import get_db
    from backend.main import app
    from backend.models.tables import GenerationJob
    from backend.schemas.requests import GenerateRequest

    approved = plan(client, request, headers)
    if not isinstance(approved, dict):
        return approved
    submitted = client.post("/api/generation-jobs", json=approved, headers=headers)
    if submitted.status_code != 202:
        return submitted
    job_id = submitted.json()["job_id"]
    with contextmanager(app.dependency_overrides[get_db])() as db:
        from backend.services import transitions

        job = db.get(GenerationJob, job_id)
        transitions.change(db, job, "running", actor="system:generation-worker", reason="claimed (test)")
        db.commit()
        try:
            output = generation(GenerateRequest(**approved), db, job_id=job_id)
        except HTTPException as exc:
            return _response(exc.status_code, {"detail": exc.detail})
        job = db.get(GenerationJob, job_id)
        return _response(201, {**output, "job_status": job.status, "job_message": job.message})
