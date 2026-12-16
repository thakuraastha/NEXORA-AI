"""Platform release history (DEP-11, CD-9): the outcome of every platform deploy, where the backend can show it.

deploy/gcp/deploy_on_vm.sh records each outcome through scripts/ci/platform_release.py: the tested commit SHA,
the digest-pinned platform image, when the deploy started and finished, the result (success, rolled_back or
failed) and, when it rolled back, which revision each Deployment was restored to and whether that was the last
verified release or only the previous one. The record reuses the existing tables: a ``deployments`` row with
environment "platform" (migration 0010 adds its commit SHA and start time) and, for a rollback, a
``rollback_events`` row linked to it. The body carries no credential, and recording is idempotent: the same
commit and start time are one release, so the deploy script can resend entries the backend missed. Migration 0013
enforces that in the database (unique index on environment, commit SHA and start time); a concurrent duplicate that
loses the race is answered like a resend (200 with the recorded release).
"""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.core.database import get_db
from backend.core.security import admin
from backend.models.tables import Deployment, RollbackEvent

router = APIRouter(tags=["Kubernetes"], dependencies=[Depends(admin)])

PLATFORM = "platform"
PLATFORM_TARGET = "nexora-platform"
NAMESPACE = "nexora"
MAX_BODY_BYTES = 16_000
IMAGE = r"^[a-z0-9.-]+/[A-Za-z0-9_./-]+@sha256:[a-f0-9]{64}$"
# superseded_by_newer_deployment: the rollback found a newer deployment than this deploy's own (another
# generation) and did not overwrite it; fenced_out: another operation owns the Deployment (newer fence token or
# lost Lease); interrupted: the deploy was killed before it could record anything (found by the next deploy).
RECOVERY = Literal["not_required", "verified", "rollback_failed", "no_previous_template",
                   "superseded_by_newer_deployment", "fenced_out", "interrupted"]


def bounded_body(request: Request):
    length = request.headers.get("content-length")
    if length is None or not length.isdigit() or int(length) > MAX_BODY_BYTES:
        raise HTTPException(413, f"Release record must declare a Content-Length of at most {MAX_BODY_BYTES} bytes")


def operator_write(request: Request):
    # Release history is evidence: recording it needs operator access, reading it developer access.
    if getattr(request.state, "role", None) != "operator":
        raise HTTPException(403, "Operator access required")


class RollbackTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    deployment: Literal["nexora-backend", "nexora-frontend"]
    kind: Literal["verified", "previous"]
    revision: str = Field(default="", max_length=12, pattern=r"^[0-9]*$")
    image: str = Field(default="", max_length=300, pattern=r"^$|" + IMAGE)
    commit_sha: str = Field(default="", pattern=r"^$|^[a-f0-9]{40}$")


class Observed(BaseModel):
    model_config = ConfigDict(extra="forbid")
    deployment: Literal["nexora-backend", "nexora-frontend"]
    image: str = Field(default="", max_length=300)
    revision: str = Field(default="", max_length=12, pattern=r"^[0-9]*$")


class PlatformRelease(BaseModel):
    model_config = ConfigDict(extra="forbid")
    commit_sha: str = Field(pattern=r"^[a-f0-9]{40}$")
    image: str = Field(max_length=300, pattern=IMAGE)
    started_at: AwareDatetime
    finished_at: AwareDatetime
    result: Literal["success", "rolled_back", "failed", "interrupted"]
    recovery: RECOVERY = "not_required"
    exit_code: int | None = Field(default=0, ge=0, le=255)  # None only for an interrupted deploy (never exited)
    rollback_target: list[RollbackTarget] = Field(default_factory=list, max_length=2)
    observed: list[Observed] = Field(default_factory=list, max_length=2)  # running when an interruption was found

    @model_validator(mode="after")
    def consistent(self):
        if self.finished_at < self.started_at:
            raise ValueError("finished_at is before started_at")
        if (self.result == "interrupted") != (self.recovery == "interrupted") or \
                (self.result == "interrupted") != (self.exit_code is None):
            raise ValueError("an interrupted deploy has recovery interrupted and no exit code")
        if (self.result == "success") != (self.exit_code == 0):
            raise ValueError("a release succeeds exactly when the deploy exited 0")
        if (self.result == "rolled_back") != (self.recovery == "verified"):
            raise ValueError("a release is rolled back exactly when its recovery was verified")
        if self.result == "success" and (self.recovery != "not_required" or self.rollback_target):
            raise ValueError("a successful release has no rollback")
        return self


def target_text(targets):
    """One line per restored Deployment, e.g. 'nexora-backend revision 12 (last verified, commit abc123456789)'."""
    parts = []
    for t in targets:
        label = "last verified" if t["kind"] == "verified" else "previous; no verified marker"
        if t.get("commit_sha"):
            label += ", commit " + t["commit_sha"][:12]
        parts.append(f"{t['deployment']} revision {t.get('revision') or '?'} ({label})")
    return "; ".join(parts)


def naive_utc(value):
    # SQLite stores naive datetimes; every timestamp in this table is UTC.
    from datetime import timezone

    return value.astimezone(timezone.utc).replace(tzinfo=None)


def view(row, event):
    return {
        "id": row.id,
        "commit_sha": row.commit_sha,
        "image": row.image_reference,
        "image_digest": row.image_digest,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "finished_at": row.deployed_at.isoformat() if row.deployed_at else None,
        "result": row.status,
        "recovery": event.status if event else "not_required",
        "rollback_target": event.restored_revision if event else "",
        "rollback_reason": event.reason if event else "",
    }


def recorded(db, commit_sha, started):
    return db.scalar(select(Deployment).where(Deployment.environment == PLATFORM, Deployment.commit_sha == commit_sha,
                                              Deployment.started_at == started))


def already_recorded(db, row, response):
    response.status_code = 200
    return view(row, db.scalar(select(RollbackEvent).where(RollbackEvent.deployment_id == row.id)))


@router.post("/api/platform-releases", status_code=201, dependencies=[Depends(operator_write), Depends(bounded_body)])
def record_release(body: PlatformRelease, response: Response, db: Session = Depends(get_db)):
    from sqlalchemy.exc import IntegrityError

    started = naive_utc(body.started_at)
    row = recorded(db, body.commit_sha, started)
    if row is not None:  # Resent after an earlier failure to reach the backend: already recorded.
        return already_recorded(db, row, response)
    row = Deployment(
        namespace=NAMESPACE, deployment_name=PLATFORM_TARGET, environment=PLATFORM,
        image_reference=body.image, image_digest=body.image.split("@", 1)[1], revision="",
        status=body.result, commit_sha=body.commit_sha, started_at=started, deployed_at=naive_utc(body.finished_at),
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError:  # a concurrent resend recorded it between the check above and this insert
        db.rollback()
        row = recorded(db, body.commit_sha, started)
        if row is None:
            raise
        return already_recorded(db, row, response)
    event = None
    if body.recovery != "not_required":
        targets = [t.model_dump() for t in body.rollback_target]
        unverified = [t["deployment"] for t in targets if t["kind"] == "previous"]
        reason = f"Platform deploy exited {body.exit_code}; automatic rollback to the last verified release"
        if unverified:
            reason += " (previous release for " + ", ".join(unverified) + ": no last-verified marker)"
        if body.recovery in ("superseded_by_newer_deployment", "fenced_out"):
            reason += f"; rollback stopped: {body.recovery} (a newer deployment was left in place)"
        if body.recovery == "interrupted":
            running = "; ".join(f"{o.deployment} {o.image or '?'} revision {o.revision or '?'}" for o in body.observed)
            reason = ("Platform deploy was killed before it recorded an outcome (found by the next deploy); running "
                      f"then: {running or 'not observed'}; nothing was redeployed")
        event = RollbackEvent(
            deployment_id=row.id, deployment_name=PLATFORM_TARGET, failed_revision=body.commit_sha,
            restored_revision=target_text(targets), reason=reason, created_at=naive_utc(body.finished_at),
            status="recovered" if body.recovery == "verified" else body.recovery,
        )
        db.add(event)
    db.commit()
    return view(row, event)


@router.get("/api/platform-releases")
def platform_releases(db: Session = Depends(get_db)):
    rows = list(db.scalars(select(Deployment).where(Deployment.environment == PLATFORM)
                           .order_by(Deployment.id.desc()).limit(100)))
    events = {e.deployment_id: e for e in db.scalars(select(RollbackEvent).where(
        RollbackEvent.deployment_id.in_([r.id for r in rows])))} if rows else {}
    return [view(row, events.get(row.id)) for row in rows]
