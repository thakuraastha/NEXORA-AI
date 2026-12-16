"""Benchmark acceptance validation: the generic runtime check plus a hand-written spec's API and browser tests.

The tests are fixed in the validation image (benchmarks/generation), selected here by spec id only, and run in the same
restricted Kubernetes Job as the generated app. Results are kept as a separate "acceptance" check: they never stand in
for the runtime check that publishing requires.
"""

import uuid
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy.orm import Session
from backend.api.projects import fetch
from backend.core.database import get_db
from backend.core.security import admin, content_hash
from backend.models.tables import ArtifactCheck

router = APIRouter(tags=["Generation benchmark"])


class AcceptanceValidation(BaseModel):
    content_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    approved: StrictBool
    spec_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{2,63}$")
    timeout_seconds: int = Field(default=240, ge=100, le=600)


@router.post("/api/projects/{project_id}/acceptance-validation", dependencies=[Depends(admin)])
def acceptance_validation(project_id: int, body: AcceptanceValidation, db: Session = Depends(get_db)):
    project = fetch(db, project_id)
    if (
        not body.approved
        or project.approved_hash != body.content_hash
        or content_hash(project.files) != body.content_hash
    ):
        raise HTTPException(409, "Review and approve this exact source before isolated execution")
    from backend.services.artifact_validation import acceptance_options, validate_runtime

    result = validate_runtime(dict(project.files), acceptance=acceptance_options(body.spec_id, body.timeout_seconds))
    db.add(
        ArtifactCheck(
            id=uuid.uuid4().hex,
            project_id=project_id,
            content_hash=body.content_hash,
            kind="acceptance",
            result=result,
        )
    )
    db.commit()
    return {"content_hash": body.content_hash, **result}
