"""Incident memory API: browse and search past failures; record verified fix outcomes."""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.core.database import get_db
from backend.core.security import admin, redact
from backend.models.tables import Incident
from backend.services import incident_service
from backend.services.rag_service import retrieval_query

# Incidents hold redacted failure logs and code fixes: every route needs workspace authentication.
router = APIRouter(tags=["Incidents"], dependencies=[Depends(admin)])


class IncidentOutcome(BaseModel):
    validation_status: str | None = None
    deployment_status: str | None = None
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


@router.get("/api/incidents/{incident_id}")
def incident(incident_id: int, db: Session = Depends(get_db)):
    row = db.get(Incident, incident_id)
    if row is None:
        raise HTTPException(404, "Incident not found")
    return {**incident_service.summary(row, end=incident_service.ended(db, [row.id]).get(row.id)),
            "signal": row.signal, "fix_json": row.fix_json,
            "validation_status": row.validation_status, "deployment_status": row.deployment_status,
            "project_id": row.project_id, "diagnosis_id": row.diagnosis_id}


@router.patch("/api/incidents/{incident_id}")
def record_outcome(incident_id: int, body: IncidentOutcome, db: Session = Depends(get_db)):
    row = db.get(Incident, incident_id)
    if row is None:
        raise HTTPException(404, "Incident not found")
    incident_service.update(db, row, validation_status=body.validation_status,
                            deployment_status=body.deployment_status, resolution=body.resolution)
    db.commit()
    return incident_service.summary(row)
