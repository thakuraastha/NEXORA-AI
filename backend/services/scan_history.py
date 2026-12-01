"""Bounded CVE history: summaries of image vulnerability scans, kept per image digest."""
from datetime import timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.models.tables import VulnerabilityScan

# Only the most recently recorded scans are kept; older summaries are pruned on each insert.
RETENTION = 200
SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN")


def summary(row: VulnerabilityScan):
    return {"id": row.id, "image": row.image, "image_digest": row.image_digest, "source": row.source,
            "scanner": row.scanner, "scanned_at": row.scanned_at.isoformat(), "counts": row.counts_json,
            "total": sum(row.counts_json.get(s, 0) for s in SEVERITIES), "top_findings": row.top_findings_json,
            "recorded_by": row.recorded_by, "received_at": row.received_at.isoformat()}


def record(db: Session, scan: dict, actor: str):
    """Store one scan summary; a repeat of the same digest and scan time returns the stored row."""
    scanned_at = scan["scanned_at"].astimezone(timezone.utc)
    existing = db.scalar(select(VulnerabilityScan).where(VulnerabilityScan.image_digest == scan["image_digest"],
                                                         VulnerabilityScan.scanned_at == scanned_at))
    if existing is not None:
        return existing, False
    row = VulnerabilityScan(image=scan["image"], image_digest=scan["image_digest"], source=scan["source"],
                            scanner=scan.get("scanner", ""), scanned_at=scanned_at, counts_json=scan["counts"],
                            top_findings_json=scan["top_findings"], recorded_by=actor[:64])
    db.add(row)
    db.flush()
    prune(db, RETENTION)
    return row, True


def prune(db: Session, keep: int):
    """Delete everything older than the newest `keep` recorded scans."""
    cutoff = db.scalar(select(VulnerabilityScan.id).order_by(VulnerabilityScan.id.desc()).offset(keep - 1).limit(1))
    if cutoff is not None:
        db.execute(delete(VulnerabilityScan).where(VulnerabilityScan.id < cutoff))


def history(db: Session, image_digest: str | None = None, image: str | None = None, limit: int = 50):
    """Newest scan first (scan time, then recording order)."""
    query = select(VulnerabilityScan).order_by(VulnerabilityScan.scanned_at.desc(), VulnerabilityScan.id.desc())
    if image_digest:
        query = query.where(VulnerabilityScan.image_digest == image_digest)
    if image:
        query = query.where(VulnerabilityScan.image == image)
    return [summary(row) for row in db.scalars(query.limit(limit))]
