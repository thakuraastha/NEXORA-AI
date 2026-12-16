import json
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from backend.core.database import get_db
from backend.core.security import admin, content_hash, editable_path, redact
from backend.api.projects import fetch
from sqlalchemy import select
from backend.models.tables import Diagnosis, Incident
from backend.services import incident_service
from backend.schemas.requests import LogRequest, FixRequest, ApproveRequest
from backend.services.rag_service import diagnose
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
    """Diagnose with recall of similar past incidents, then remember this one. A CI failure log (scripts/ci/run.py
    puts its STB-5 record on the first line) also gets its severity from that record; other pasted logs carry no
    impact evidence and keep severity unknown."""
    from backend.services import severity

    row, incident, result = incident_service.diagnose_with_memory(db, log, diagnose, project_id, source, call=ai_call)
    record = severity.ci_record(log)
    if record is not None:
        severity.assess(db, incident, kind="ci_step", ci_category=str(record.get("category") or ""))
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
    from backend.services import approvals

    # Was the source this patch applies to approved by an operator? Then everything that would execute in
    # validation has been reviewed by a person: the approved source plus this admin-approved patch.
    base_approved = approvals.source_approval(db, p) is not None
    p.files = {**p.files, path: proposal["after"]}
    p.approved_hash = ""
    db.commit()
    runtime = validate_fixed_source(db, p, base_approved)
    return {
        "project_id": p.id,
        "status": "patch_staged_for_review",
        "content_hash": content_hash(p.files),
        "findings": runtime["findings"],
        "runtime": runtime["runtime"],
        "message": "Runtime validation of the patched source: " + runtime["runtime"]["status"]
        + ". Review and approve the updated project before opening a GitHub pull request",
    }


def validate_fixed_source(db, project, base_approved):
    """After a fix: persist the findings of the new hash, then run the existing runtime validation for it
    (artifact_validation.validate_runtime, synchronous) and record the result as its ``runtime`` check, so
    the operator approves a version whose runtime evidence already exists.

    Generated code is executed only when the pre-fix source had an operator approval and the new hash has
    no error findings; otherwise the result is recorded as not_run with the reason."""
    import uuid

    from backend.models.tables import ArtifactCheck
    from backend.services import generation_findings

    version = content_hash(project.files)
    found = generation_findings.current(db, project, origin="fix")
    blocking = generation_findings.errors(found.result["findings"])
    if not base_approved:
        result = {"status": "not_run", "executor": "none",
                  "detail": "The source this fix was applied to was never approved by an operator, so its code is "
                            "not executed before review. Approve the current source, then validate it."}
    elif blocking:
        result = {"status": "not_run", "executor": "none",
                  "detail": "Not executed: " + generation_findings.summary(found.result["findings"])}
    else:
        from backend.services.artifact_validation import validate_runtime

        try:
            result = validate_runtime(dict(project.files))
        except Exception as exc:  # noqa: BLE001 - the applied patch stays; the failure is the recorded result
            result = {"status": "unavailable", "executor": "kubernetes",
                      "detail": f"Runtime validation could not run ({type(exc).__name__}); retry it from review"}
    db.add(ArtifactCheck(id=uuid.uuid4().hex, project_id=project.id, content_hash=version, kind="runtime",
                         result={**result, "trigger": "code_fix"}))
    db.commit()
    return {"findings": {"id": found.id, "counts": found.result["counts"], "blocking": found.result["blocking"]},
            "runtime": result}
