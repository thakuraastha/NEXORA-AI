import json
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from backend.core.database import get_db
from backend.core.security import admin, content_hash, editable_path
from backend.api.projects import fetch
from sqlalchemy import select
from backend.core.security import redact
from backend.models.tables import Diagnosis, Incident
from backend.services import incident_service
from backend.schemas.requests import LogRequest, FixRequest, ApproveRequest
from backend.services.rag_service import diagnose, retrieval_query
from backend.services.fix_service import suggest

router = APIRouter(tags=["Diagnostics"])


def ai_call(fn):
    try:
        return fn()
    except ValueError:
        raise
    except Exception as exc:
        raise HTTPException(
            503, f"AI/retrieval service unavailable ({type(exc).__name__}); check Ollama and RAG ingestion"
        ) from exc


def remembered_diagnosis(db, log, project_id, source="diagnosis"):
    """Diagnose with recall of similar past incidents, then remember this one."""
    signal = retrieval_query(redact(log))
    past = incident_service.similar(db, signal)
    result = ai_call(lambda: diagnose(log, past))
    row = Diagnosis(project_id=project_id, error_summary=result["summary"], evidence_json=result)
    db.add(row)
    db.flush()
    incident = incident_service.record(db, signal=signal, diagnosis=result, source=source,
                                       project_id=project_id, diagnosis_id=row.id)
    return row, incident, result


@router.post("/api/diagnose")
def diagnosis(body: LogRequest, db: Session = Depends(get_db)):
    if body.project_id is not None:
        fetch(db, body.project_id)
    row, incident, result = remembered_diagnosis(db, body.log, body.project_id)
    db.commit()
    return {"diagnosis_id": row.id, "incident_id": incident.id, **result}


@router.post("/api/fixes/suggest")
def fix(body: FixRequest, db: Session = Depends(get_db)):
    editable_path(body.file_path)
    if body.project_id is not None:
        p = fetch(db, body.project_id)
        if p.files.get(body.file_path) != body.before:
            raise HTTPException(409, "Before text does not match current project file")
    result = None
    if body.diagnosis_id is not None:
        previous = db.get(Diagnosis, body.diagnosis_id)
        # Only the diagnosis of this exact (redacted) log may be reused.
        if previous and previous.evidence_json.get("redacted_log") == redact(body.log):
            result = previous.evidence_json
    if result is None:
        _, incident, result = remembered_diagnosis(db, body.log, body.project_id)
    else:
        incident = db.scalars(select(Incident).where(Incident.diagnosis_id == body.diagnosis_id)).first()
    proposal = ai_call(lambda: suggest(body.log, body.file_path, body.before, result))
    row = Diagnosis(
        project_id=body.project_id,
        error_summary=result["summary"],
        evidence_json=result,
        suggested_fix=json.dumps(proposal),
    )
    db.add(row)
    if incident is not None:
        incident_service.update(db, incident, fix=proposal)
    db.commit()
    return {"diagnosis_id": row.id, "incident_id": incident.id if incident else None, **proposal, "diagnosis": result}


@router.post("/api/fixes/{diagnosis_id}/apply", dependencies=[Depends(admin)])
def apply(diagnosis_id: int, body: ApproveRequest, db: Session = Depends(get_db)):
    row = db.get(Diagnosis, diagnosis_id)
    if row is None or not row.suggested_fix or row.project_id is None:
        raise HTTPException(404, "No project patch proposal found")
    proposal = json.loads(row.suggested_fix)
    if proposal["content_hash"] != body.content_hash:
        raise HTTPException(409, "Patch approval hash does not match")
    p = fetch(db, row.project_id)
    path = editable_path(proposal["file_path"])
    if p.files.get(path) != proposal["before"]:
        raise HTTPException(409, "Source changed since proposal; request a new fix")
    p.files = {**p.files, path: proposal["after"]}
    p.approved_hash = ""
    db.commit()
    return {
        "project_id": p.id,
        "status": "patch_staged_for_review",
        "content_hash": content_hash(p.files),
        "message": "Review and approve the updated project before opening a GitHub pull request",
    }
