"""Artifact-bound approvals: who authorised which exact artifact, as append-only ApprovalRecord rows.

What one approval authorises ("single use"), per subject:

- project_source: exactly one source content hash. Changed source (any other hash) needs a new approval. The
  first healthy release that resolves an image digest appends a ``release`` record binding the approval to that
  commit SHA and digest; from then on the approval only authorises that revision and digest. A staging redeploy
  is pinned to the bound digest, production promotion must use the digest bound in staging, and a release of
  another commit or digest is refused until an operator approves again (which starts a new binding).
- delivery: one GitHub delivery, approved once (unique use key ``delivery:<id>``), bound to its commit SHA and
  the staging digest it is pinned to.
- healing_run: one validated remediation plan hash for one run, approved once (unique use key
  ``healing_run:<id>`` plus a compare-and-set on the run status).
- generation_plan: a developer's approval of one scope plan (content_hash is the plan hash), consumed by
  exactly one generation job (unique use key ``generation_plan:<id>``); reusing the plan is refused (409).
"""
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.core.security import content_hash as files_hash
from backend.models.tables import ApprovalRecord

SOURCE = "project_source"
RELEASE = "release"
DELIVERY = "delivery"
HEALING = "healing_run"
PLAN = "generation_plan"


class AlreadyApproved(Exception):
    """A single-use subject already has its approval."""


def record(db, *, subject_type, subject_id, approver, role, content_hash="", source_revision="", image_digest=None,
           parent=None, use_key=None, reason="", workspace_id=None):
    """Append one approval record (flushed, not committed: it commits with the action it authorises).

    A duplicate use_key rolls the whole session back (nothing the caller staged is kept) and raises AlreadyApproved."""
    row = ApprovalRecord(subject_type=subject_type, subject_id=str(subject_id), approver=approver or "unknown",
                         approver_role=role or "unknown", content_hash=content_hash or "",
                         source_revision=source_revision or "", image_digest=image_digest or None,
                         parent_id=parent.id if parent is not None else None, use_key=use_key, reason=reason,
                         workspace_id=workspace_id)
    db.add(row)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise AlreadyApproved(f"{subject_type} {subject_id} was already approved") from exc
    return row


def latest(db, subject_type, subject_id, **filters):
    query = select(ApprovalRecord).where(ApprovalRecord.subject_type == subject_type,
                                         ApprovalRecord.subject_id == str(subject_id))
    for name, value in filters.items():
        query = query.where(getattr(ApprovalRecord, name) == value)
    return db.scalar(query.order_by(ApprovalRecord.id.desc()).limit(1))


def source_approval(db, project):
    """The newest approval of the project's current source, or None."""
    return latest(db, SOURCE, project.id, content_hash=files_hash(project.files)) if project.files else None


def require_source_approval(db, project, requested_hash=None):
    """The approval authorising the project's current source; 409 naming both hashes when the artifact changed."""
    current = files_hash(project.files)
    if requested_hash is not None and requested_hash != current:
        raise HTTPException(409, f"Requested content hash {requested_hash} is not the current artifact {current}; "
                                 "reload and review the current source")
    found = source_approval(db, project)
    if found is not None:
        return found
    previous = latest(db, SOURCE, project.id)
    if previous is not None:
        raise HTTPException(409, f"Artifact changed since approval: approved content hash {previous.content_hash}, "
                                 f"current artifact {current}; an operator must review and approve it again")
    raise HTTPException(409, f"No recorded approval for content hash {current}; an operator must approve this exact source")


def bindings(db, approval):
    return list(db.scalars(select(ApprovalRecord).where(ApprovalRecord.parent_id == approval.id)
                           .order_by(ApprovalRecord.id)))


def bound_digest(db, approval, revision):
    """The image digest the approval is already bound to (None before its first resolved release).

    Refuses (409) a release of a different commit than the approval was bound to."""
    rows = [row for row in bindings(db, approval) if row.image_digest]
    if not rows:
        return None
    first = rows[0]
    if first.source_revision and first.source_revision != revision:
        raise HTTPException(409, f"Approval #{approval.id} is bound to revision {first.source_revision}, not {revision}; "
                                 "an operator must approve again to release another build")
    return first.image_digest


def pinned(image, digest):
    """``ghcr.io/org/app:<sha>`` with ``sha256:…`` -> ``ghcr.io/org/app@sha256:…`` (immutable reference)."""
    repository = image.split("@", 1)[0].rsplit(":", 1)[0]
    return f"{repository}@{digest}"


def view(row):
    if row is None:
        return None
    return {"id": row.id, "subject_type": row.subject_type, "subject_id": row.subject_id,
            "approver": row.approver, "approver_role": row.approver_role,
            "approved_at": row.created_at.isoformat() if row.created_at else None,
            "content_hash": row.content_hash, "source_revision": row.source_revision or None,
            "image_digest": row.image_digest, "parent_id": row.parent_id, "reason": row.reason}


def source_view(db, project):
    """Approval state of the project's current source for display: approver, time, hash, bound commit/digest."""
    approval = source_approval(db, project)
    if approval is None:
        return None
    data = view(approval)
    bound = [row for row in bindings(db, approval) if row.image_digest]
    if bound:
        data["source_revision"], data["image_digest"] = bound[0].source_revision or None, bound[0].image_digest
    return data
