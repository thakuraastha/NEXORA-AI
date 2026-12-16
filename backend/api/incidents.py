"""Incident memory API: browse and search past failures; annotate them (operators only).

Validation and deployment outcomes are never set here: only the system writes them, from a verified isolated
validation or a verified redeployment (healing_service). Those two fields decide whether an incident's fix is
trusted knowledge for later diagnoses, so a caller must not be able to declare them."""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.core.database import get_db
from backend.core.security import admin, operator_required, redact
from backend.models.tables import Incident
from backend.services import incident_service
from backend.services.rag_service import retrieval_query

# Incidents hold redacted failure logs and code fixes: every route needs workspace authentication.
router = APIRouter(tags=["Incidents"], dependencies=[Depends(admin)])


class IncidentOutcome(BaseModel):
    # validation_status / deployment_status are refused (422): they come only from verified outcomes.
    model_config = ConfigDict(extra="forbid")
    resolution: str | None = Field(default=None, max_length=3000)


@router.get("/api/incidents")
def incidents(q: str | None = Query(default=None, max_length=30000), limit: int = Query(default=50, ge=1, le=200),
              category: str | None = Query(default=None, max_length=64, pattern=r"^[a-z0-9_:-]+$"),
              trusted: bool | None = None, db: Session = Depends(get_db)):
    """Latest incidents, or - with q (a failure log) - the most similar past incidents. category and
    trusted filter both forms (metadata filtering on the vector index for similarity search)."""
    if q:
        where = {k: v for k, v in {"category": category, "trusted": trusted}.items() if v is not None}
        if len(where) > 1:
            where = {"$and": [{k: v} for k, v in where.items()]}
        return incident_service.similar(db, retrieval_query(redact(q)), k=min(limit, 10), where=where or None)
    query = select(Incident).order_by(Incident.updated_at.desc())
    if category:
        query = query.where(Incident.category == category)
    found = list(db.scalars(query.limit(limit * (3 if trusted is not None else 1))))
    finished = incident_service.ended(db, [row.id for row in found])
    rows = [incident_service.summary(row, end=finished.get(row.id)) for row in found]
    return [r for r in rows if trusted is None or r["trusted"] is trusted][:limit]


# Declared before /api/incidents/{incident_id} so the literal paths are not parsed as an id.
@router.get("/api/incidents/memory/version")
def memory_version():
    """Knowledge-base versions and embedding models held by the incident vector collection (read-only)."""
    try:
        return incident_service.versions()
    except Exception as exc:
        raise HTTPException(503, f"Incident memory index unavailable: {type(exc).__name__}") from exc


@router.post("/api/incidents/memory/reindex")
def memory_reindex(db: Session = Depends(get_db)):
    """Rebuild every incident's vector document from SQLite at the current knowledge-base version."""
    try:
        written = incident_service.reindex(db)
        return {"reindexed": written, **incident_service.versions()}
    except Exception as exc:
        raise HTTPException(503, f"Incident memory index unavailable: {type(exc).__name__}") from exc


@router.get("/api/incidents/{incident_id}")
def incident(incident_id: int, db: Session = Depends(get_db)):
    row = db.get(Incident, incident_id)
    if row is None:
        raise HTTPException(404, "Incident not found")
    return {**incident_service.summary(row, end=incident_service.ended(db, [row.id]).get(row.id)),
            "signal": row.signal, "fix_json": row.fix_json,
            "validation_status": row.validation_status, "deployment_status": row.deployment_status,
            "project_id": row.project_id, "diagnosis_id": row.diagnosis_id}


@router.patch("/api/incidents/{incident_id}", dependencies=[Depends(operator_required)])
def record_outcome(incident_id: int, body: IncidentOutcome, db: Session = Depends(get_db)):
    row = db.get(Incident, incident_id)
    if row is None:
        raise HTTPException(404, "Incident not found")
    incident_service.update(db, row, resolution=body.resolution)
    db.commit()
    return incident_service.summary(row)
