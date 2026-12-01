"""CVE history API: bounded summaries of image vulnerability scans, per image digest.

The body is a summary, never a raw scanner report: scripts/ci/trivy_summary.py turns a Trivy JSON
report into it. Nothing posts summaries automatically yet. CI and Cloud Build hold no NEXORA operator
credential, so the post (after the scan in deploy/gcp/cloudbuild.yaml, scan-built-images step) is
left out until a scoped token exists; an operator can record a summary with this endpoint meanwhile.
"""
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from backend.core.database import get_db
from backend.core.security import admin
from backend.services import scan_history

router = APIRouter(prefix="/api/security", tags=["Security"], dependencies=[Depends(admin)])

MAX_BODY_BYTES = 64_000
MAX_TOP_FINDINGS = 20
DIGEST = r"^sha256:[a-f0-9]{64}$"


def bounded_body(request: Request):
    length = request.headers.get("content-length")
    if length is None or not length.isdigit() or int(length) > MAX_BODY_BYTES:
        raise HTTPException(413, f"Scan summary must declare a Content-Length of at most {MAX_BODY_BYTES} bytes")


def operator_write(request: Request):
    # Scan history is release evidence: recording it needs operator access, reading it developer access.
    if getattr(request.state, "role", None) != "operator":
        raise HTTPException(403, "Operator access required")


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9._:-]{2,63}$")
    severity: Literal["CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"]
    package: str = Field(default="", max_length=200, pattern=r"^[\x20-\x7e]*$")


class Counts(BaseModel):
    model_config = ConfigDict(extra="forbid")
    CRITICAL: int = Field(default=0, ge=0, le=1_000_000)
    HIGH: int = Field(default=0, ge=0, le=1_000_000)
    MEDIUM: int = Field(default=0, ge=0, le=1_000_000)
    LOW: int = Field(default=0, ge=0, le=1_000_000)
    UNKNOWN: int = Field(default=0, ge=0, le=1_000_000)


class ScanSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    image: str = Field(min_length=1, max_length=300, pattern=r"^[A-Za-z0-9][A-Za-z0-9._/:@-]*$")
    image_digest: str = Field(pattern=DIGEST)
    source: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,31}$")
    scanner: str = Field(default="", max_length=64, pattern=r"^[\x20-\x7e]*$")
    scanned_at: AwareDatetime
    counts: Counts
    top_findings: list[Finding] = Field(default_factory=list, max_length=MAX_TOP_FINDINGS)

    @model_validator(mode="after")
    def consistent(self):
        if self.scanned_at > datetime.now(timezone.utc) + timedelta(minutes=5):
            raise ValueError("scanned_at is in the future")
        for finding in self.top_findings:
            if sum(f.severity == finding.severity for f in self.top_findings) > getattr(self.counts, finding.severity):
                raise ValueError(f"top_findings lists more {finding.severity} findings than counts reports")
        return self


@router.post("/scans", status_code=201, dependencies=[Depends(operator_write), Depends(bounded_body)])
def record_scan(body: ScanSummary, request: Request, response: Response, db: Session = Depends(get_db)):
    row, created = scan_history.record(db, body.model_dump(), request.state.actor)
    db.commit()
    if not created:
        response.status_code = 200
    return scan_history.summary(row)


@router.get("/scans")
def scans(image_digest: str | None = Query(default=None, pattern=DIGEST),
          image: str | None = Query(default=None, max_length=300),
          limit: int = Query(default=50, ge=1, le=scan_history.RETENTION), db: Session = Depends(get_db)):
    return scan_history.history(db, image_digest=image_digest, image=image, limit=limit)
