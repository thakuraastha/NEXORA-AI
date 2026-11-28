"""Static scan/review/proposal API using NEXORA workspace roles and SQL history."""

import csv
import io
import json
import uuid
from fastapi import APIRouter, Depends, HTTPException, Request, Header
from fastapi.responses import Response
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from backend.core.database import get_db
from backend.core.security import admin
from backend.core.config import ROOT, settings
from backend.models.tables import DeadScan, DeadFinding, DeadOccurrence, DeadReviewEvent, DeadPatch, Project, now
from backend.schemas.deadcode import ScanRequest, ReviewRequest, PatchRequest
from backend.services.deadcode.analyzer import digest
from backend.services.deadcode.scans import schedule
from pydantic import BaseModel, Field, StrictBool


def reader(request: Request, authorization: str = Header(default="")):
    from backend.core.security import identity

    actor, role = identity(authorization)
    request.state.actor, request.state.role = actor, role


router = APIRouter(prefix="/api/dead-code", tags=["Dead-code candidates"], dependencies=[Depends(reader)])


def scan_or_404(db, identifier):
    scan = db.get(DeadScan, identifier)
    if scan is None:
        raise HTTPException(404, "Scan not found")
    return scan


def finding_or_404(db, identifier):
    finding = db.get(DeadFinding, identifier)
    if finding is None:
        raise HTTPException(404, "Finding not found")
    return finding


def scan_view(scan):
    return {
        "id": scan.id,
        "analyzer_version": scan.analysis.get("analyzer_version", "not recorded"),
        "source_key": scan.source_key,
        "status": scan.status,
        "progress": scan.progress,
        "provenance": scan.provenance,
        "configuration": {k: v for k, v in scan.configuration.items() if k != "files"},
        "error": scan.error,
        "created_at": scan.created_at,
        "completed_at": scan.completed_at,
        "timing": scan.analysis.get("timing", {}),
        "failed_files": scan.analysis.get("failed_files", {}),
        "coverage": {
            "parsed_files": len(scan.analysis.get("parsed_files", [])),
            "symbols": len(scan.analysis.get("nodes", [])),
            "relationships": len(scan.analysis.get("edges", [])),
            "entry_points": len(scan.analysis.get("roots", [])),
            "unresolved": len(scan.analysis.get("unresolved", [])),
        },
    }


def occurrence_views(db, scan_id):
    rows = db.execute(
        select(DeadOccurrence, DeadFinding)
        .join(DeadFinding, DeadFinding.id == DeadOccurrence.finding_id)
        .where(DeadOccurrence.scan_id == scan_id)
    ).all()
    result = []
    for occurrence, finding in rows:
        result.append(
            {
                "id": finding.id,
                "scan_id": scan_id,
                **occurrence.evidence,
                "review_status": finding.status,
                "owner": finding.owner,
                "resolution": finding.resolution,
                "first_seen": finding.first_seen,
                "last_seen": finding.last_seen,
            }
        )
    return result


@router.post("/scans", status_code=202, dependencies=[Depends(admin)])
def create_scan(body: ScanRequest, db: Session = Depends(get_db), request: Request = None):
    configuration = body.model_dump()
    if body.mode == "project" and db.get(Project, body.project_id) is None:
        raise HTTPException(404, "Project not found")
    if body.mode == "workspace":
        path = (ROOT / body.directory).resolve()
        from backend.services.deadcode.ingestion import EXCLUDE

        if path.is_relative_to(ROOT.resolve()) and any(
            part in EXCLUDE for part in path.relative_to(ROOT.resolve()).parts
        ):
            raise HTTPException(422, "Dependency, generated and runtime data directories are excluded")
        if not path.is_relative_to(ROOT.resolve()) or not path.is_dir():
            raise HTTPException(422, "Choose a directory inside NEXORA")
    if len(list(db.scalars(select(DeadScan).where(DeadScan.status.in_(["queued", "running"]))))) >= 3:
        raise HTTPException(429, "Scan queue is full")
    repository = settings().github_repository
    if body.mode == "github" and body.connection_id:
        from backend.services.github_connections import connection

        # Scans may only use repository connections the caller can see (internal callers pass no request).
        owner = getattr(getattr(request, "state", None), "actor", None)
        repository = connection(db, body.connection_id, owner, getattr(request.state, "role", None) if owner else None).repository
        configuration["repository"] = repository
    policy = {key: configuration[key] for key in ["ignore", "entry_points", "public_api", "include_tests"]}
    origin = {
        "workspace": body.directory,
        "project": str(body.project_id),
        "upload": body.label,
        "github": repository + ":" + body.branch,
    }[body.mode]
    source_key = body.mode + ":" + origin + ":" + digest(json.dumps(policy, sort_keys=True))[:16]
    scan = DeadScan(id=uuid.uuid4().hex, source_key=source_key, configuration=configuration)
    db.add(scan)
    db.commit()
    schedule(scan.id, db)
    return {"scan_id": scan.id, "status": "queued"}


@router.get("/scans")
def scans(db: Session = Depends(get_db)):
    return [scan_view(scan) for scan in db.scalars(select(DeadScan).order_by(DeadScan.created_at.desc()).limit(100))]


class PatchApproval(BaseModel):
    approved: StrictBool
    content_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    patch_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


@router.post("/patches/{patch_id}/apply", dependencies=[Depends(admin)])
def apply_to_project(patch_id: str, body: PatchApproval, request: Request, db: Session = Depends(get_db)):
    """Approve a deterministic diff into a saved project; remote changes remain a reviewed PR."""
    from backend.core.security import content_hash
    from backend.models.tables import ArtifactCheck, CodeReview
    from backend.services.ast_service import analyze
    from sqlalchemy import update

    patch = db.get(DeadPatch, patch_id)
    if not patch:
        raise HTTPException(404, "Patch not found")
    scan = db.get(DeadScan, patch.scan_id)
    if scan.configuration["mode"] != "project":
        raise HTTPException(409, "Approval applies only to a saved generated project; import external source first")
    project = db.get(Project, scan.configuration["project_id"])
    if project and scan.provenance.get("content_hash") != content_hash(project.files):
        raise HTTPException(
            409, "Run a fresh project scan bound to the current full source version before applying a removal"
        )
    if (
        not project
        or not body.approved
        or content_hash(project.files) != body.content_hash
        or digest(patch.diff) != body.patch_hash
    ):
        raise HTTPException(409, "Approval must match the exact current source and displayed diff")
    if any(project.files.get(path) != scan.sources[path] for path in patch.modified_files):
        raise HTTPException(409, "Source changed since scan; rescan before applying")
    if db.get(ArtifactCheck, "applied:" + patch_id):
        raise HTTPException(409, "This proposal was already applied")
    if any(
        db.get(DeadFinding, identifier).status not in {"confirmed_unused", "removal_proposed"}
        for identifier in patch.finding_ids
    ):
        raise HTTPException(409, "Candidate review changed; confirm unused again")
    validated = validate_patch(patch_id, db)
    if validated.validation["state"] != "applicable_not_behaviorally_tested":
        raise HTTPException(409, "All static proposal checks must pass before applying")
    original = dict(project.files)
    after = {**original, **patch.modified_files}
    reports = {path: analyze(source, path) for path, source in after.items() if path.endswith(".py")}
    if not all(report["valid"] for report in reports.values()):
        raise HTTPException(409, "Changed project has blocking static findings")
    # Conditional write rejects concurrent source edits and invalidates all prior approvals.
    changed = db.execute(
        update(Project)
        .where(Project.id == project.id, Project.files == original)
        .values(files=after, approved_hash="", repository_url="")
    )
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "Project changed during validation; review again")
    version = content_hash(after)
    db.add(
        ArtifactCheck(
            id="applied:" + patch_id,
            project_id=project.id,
            content_hash=version,
            kind="patch_approval",
            result={
                "patch_id": patch_id,
                "before_hash": body.content_hash,
                "actor": request.state.actor,
                "source_changed": True,
                "github_changed": False,
            },
        )
    )
    for path, report in reports.items():
        db.add(CodeReview(project_id=project.id, file_path=path, findings_json=report))
    for identifier in patch.finding_ids:
        db.add(
            DeadReviewEvent(
                finding_id=identifier,
                actor=request.state.actor,
                status="removal_proposed",
                reason="Developer approved patch into saved project; requires tests and GitHub publication",
            )
        )
    db.commit()
    return {
        "project_id": project.id,
        "content_hash": version,
        "status": "applied_requires_revalidation",
        "github_changed": False,
    }


@router.get("/scans/{scan_id}")
def get_scan(scan_id: str, db: Session = Depends(get_db)):
    scan = scan_or_404(db, scan_id)
    result = scan_view(scan)
    counts = dict(
        db.execute(
            select(DeadFinding.status, func.count())
            .join(DeadOccurrence, DeadOccurrence.finding_id == DeadFinding.id)
            .where(DeadOccurrence.scan_id == scan_id)
            .group_by(DeadFinding.status)
        ).all()
    )
    result["summary"] = {
        "detected_candidates": sum(counts.values()),
        "confirmed_unused": counts.get("confirmed_unused", 0),
        "suppressed": counts.get("suppressed", 0),
        "patches": db.scalar(select(func.count()).select_from(DeadPatch).where(DeadPatch.scan_id == scan_id)),
        "verified_resolutions": db.scalar(
            select(func.count())
            .select_from(DeadFinding)
            .where(DeadFinding.source_key == scan.source_key, DeadFinding.resolution == "verified_by_scan:" + scan_id)
        ),
    }
    return result


@router.post("/scans/{scan_id}/cancel", dependencies=[Depends(admin)])
def cancel(scan_id: str, db: Session = Depends(get_db)):
    from sqlalchemy import update

    scan_or_404(db, scan_id)
    db.execute(
        update(DeadScan)
        .where(DeadScan.id == scan_id, DeadScan.status.in_(["queued", "running"]))
        .values(status="cancelled", completed_at=now())
    )
    db.commit()
    return scan_view(db.get(DeadScan, scan_id))


@router.get("/scans/{scan_id}/findings")
def findings(
    scan_id: str,
    file: str | None = None,
    status: str | None = None,
    confidence: str | None = None,
    language: str | None = None,
    db: Session = Depends(get_db),
):
    scan_or_404(db, scan_id)
    return [
        f
        for f in occurrence_views(db, scan_id)
        if (not file or f["symbol"]["file"] == file)
        and (not status or f["review_status"] == status)
        and (not confidence or f["confidence"] == confidence)
        and (not language or f["symbol"]["language"] == language)
    ]


@router.get("/scans/{scan_id}/graph")
def graph(scan_id: str, db: Session = Depends(get_db)):
    scan = scan_or_404(db, scan_id)
    return scan.analysis


@router.get("/scans/{scan_id}/source")
def source(scan_id: str, file: str, db: Session = Depends(get_db)):
    scan = scan_or_404(db, scan_id)
    if file not in scan.sources:
        raise HTTPException(404, "File not part of this source snapshot")
    return {"file": file, "source": scan.sources[file], "fingerprint": digest(scan.sources[file])}


@router.get("/findings/{finding_id}/history")
def history(finding_id: str, db: Session = Depends(get_db)):
    finding_or_404(db, finding_id)
    return list(
        db.scalars(select(DeadReviewEvent).where(DeadReviewEvent.finding_id == finding_id).order_by(DeadReviewEvent.id))
    )


@router.post("/findings/{finding_id}/review", dependencies=[Depends(admin)])
def review(finding_id: str, body: ReviewRequest, request: Request, db: Session = Depends(get_db)):
    finding = finding_or_404(db, finding_id)
    owners = set(json.loads(settings().access_users_json)) | {"local-admin"}
    if body.owner and body.owner not in owners:
        raise HTTPException(422, "Owner must be a configured workspace identity")
    finding.status = body.status
    finding.owner = body.owner
    finding.resolution = "manually_declared_no_source_edit" if body.status == "resolved" else ""
    db.add(
        DeadReviewEvent(
            finding_id=finding.id,
            actor=getattr(request.state, "actor", "local-admin"),
            status=body.status,
            reason=body.reason,
            owner=body.owner,
        )
    )
    db.commit()
    return {"id": finding.id, "status": finding.status, "resolution": finding.resolution}


@router.get("/compare")
def compare(before: str, after: str, db: Session = Depends(get_db)):
    a = scan_or_404(db, before)
    b = scan_or_404(db, after)
    if a.source_key != b.source_key:
        raise HTTPException(409, "Compare scans from the same source and scope configuration")
    old = {f["id"]: f for f in occurrence_views(db, before)}
    new = {f["id"]: f for f in occurrence_views(db, after)}
    return {
        "new": sorted(new.keys() - old.keys()),
        "persisting": sorted(new.keys() & old.keys()),
        "not_redetected": sorted(old.keys() - new.keys()),
        "after_status": b.status,
        "note": "Not redetected does not mean removed or resolved; inspect coverage and resolution evidence.",
    }


@router.get("/scans/{scan_id}/export")
def export(scan_id: str, format: str = "json", db: Session = Depends(get_db)):
    scan = scan_or_404(db, scan_id)
    items = occurrence_views(db, scan_id)
    if format == "json":
        return {"scan": scan_view(scan), "findings": items}
    if format != "csv":
        raise HTTPException(422, "Choose json or csv")
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(["finding_id", "file", "symbol", "confidence", "status", "evidence"])

    def cell(value):
        text = str(value)
        return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text

    for item in items:
        writer.writerow(
            [
                cell(v)
                for v in [
                    item["id"],
                    item["symbol"]["file"],
                    item["symbol"]["qualified_name"],
                    item["confidence"],
                    item["review_status"],
                    "; ".join(item["evidence"]),
                ]
            ]
        )
    return Response(
        stream.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="dead-code-{scan_id}.csv"'},
    )


@router.post("/scans/{scan_id}/patches", dependencies=[Depends(admin)], status_code=201)
def propose_patch(scan_id: str, body: PatchRequest, request: Request, db: Session = Depends(get_db)):
    from backend.services.deadcode.patches import propose

    scan = scan_or_404(db, scan_id)
    if scan.status not in {"completed", "partial"}:
        raise HTTPException(409, "Scan must finish before proposing removal")
    occurrences = {item["id"]: item for item in occurrence_views(db, scan_id)}
    selected = []
    for identifier in body.finding_ids:
        finding = finding_or_404(db, identifier)
        if identifier not in occurrences or finding.status not in {"confirmed_unused", "removal_proposed"}:
            raise HTTPException(409, "Confirm every selected candidate unused before proposing removal")
        selected.append(occurrences[identifier])
    modified, diff, checks = propose(scan.sources, selected)
    patch = DeadPatch(
        id=uuid.uuid4().hex,
        scan_id=scan_id,
        finding_ids=body.finding_ids,
        diff=diff,
        modified_files=modified,
        validation={"state": "proposed", "checks": checks, "tested": False},
    )
    db.add(patch)
    for identifier in body.finding_ids:
        finding = db.get(DeadFinding, identifier)
        finding.status = "removal_proposed"
        db.add(
            DeadReviewEvent(
                finding_id=identifier,
                actor=getattr(request.state, "actor", "local-admin"),
                status="removal_proposed",
                reason="Deterministic proposal created; source unchanged",
            )
        )
    db.commit()
    return patch


@router.get("/patches/{patch_id}")
def patch_view(patch_id: str, db: Session = Depends(get_db)):
    patch = db.get(DeadPatch, patch_id)
    if not patch:
        raise HTTPException(404, "Patch not found")
    return patch


@router.post("/patches/{patch_id}/validate", dependencies=[Depends(admin)])
def validate_patch(patch_id: str, db: Session = Depends(get_db)):
    from backend.services.deadcode.patches import validate

    patch = db.get(DeadPatch, patch_id)
    if not patch:
        raise HTTPException(404, "Patch not found")
    scan = db.get(DeadScan, patch.scan_id)
    checks = []
    try:
        if scan.configuration["mode"] == "workspace":
            for path in patch.modified_files:
                live = ROOT / path
                if (
                    live.is_symlink()
                    or not live.resolve().is_relative_to(ROOT.resolve())
                    or live.read_text() != scan.sources[path]
                ):
                    raise ValueError("Live workspace source differs from scanned version")
        elif scan.configuration["mode"] == "project":
            project = db.get(Project, scan.configuration["project_id"])
            if not project or any(project.files.get(path) != scan.sources[path] for path in patch.modified_files):
                raise ValueError("Saved project source changed")
        elif scan.configuration["mode"] == "github":
            from backend.services.github_service import GitHubService
            from urllib.parse import quote

            if scan.configuration.get("connection_id"):
                from backend.services.github_connections import service

                gh = service(db, scan.configuration["connection_id"])
            else:
                gh = GitHubService()
            commit = gh.request("GET", "commits/" + quote(scan.configuration["branch"], safe=""))["sha"]
            if commit != scan.provenance["commit"]:
                raise ValueError("Remote branch changed since scan")
        else:
            latest = db.scalar(
                select(DeadScan)
                .where(DeadScan.source_key == scan.source_key, DeadScan.status.in_(["completed", "partial"]))
                .order_by(DeadScan.created_at.desc())
            )
            if (
                latest
                and latest.id != scan.id
                and any(latest.sources.get(path) != scan.sources[path] for path in patch.modified_files)
            ):
                raise ValueError("A newer upload changed the selected source")
        checks.append({"check": "expected_source_version", "status": "passed"})
        result = validate(scan.sources, patch.modified_files)
        result["checks"] = checks + result["checks"]
    except (ValueError, OSError) as exc:
        result = {
            "state": "stale_or_inapplicable",
            "tested": False,
            "checks": [{"check": "expected_source_version", "status": "failed", "detail": str(exc)}],
        }
    patch.validation = result
    db.commit()
    return patch


class RemotePatchApproval(BaseModel):
    approved: StrictBool
    patch_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


@router.post("/patches/{patch_id}/publish", dependencies=[Depends(admin)])
def publish_remote_patch(patch_id: str, body: RemotePatchApproval, request: Request, db: Session = Depends(get_db)):
    from backend.models.tables import DeadCodeRepositoryPublication
    from backend.api import repositories

    patch = db.get(DeadPatch, patch_id)
    if not patch:
        raise HTTPException(404, "Patch not found")
    if not body.approved or body.patch_hash != digest(patch.diff):
        raise HTTPException(409, "Approve the exact displayed removal diff")
    scan = db.get(DeadScan, patch.scan_id)
    connection_id = scan.configuration.get("connection_id")
    if scan.configuration["mode"] != "github" or not connection_id or scan.status != "completed":
        raise HTTPException(
            409, "Publish requires a completed scan from a named GitHub connection; connect and rescan first"
        )
    published = db.get(DeadCodeRepositoryPublication, patch_id)
    if not published:
        checked = validate_patch(patch_id, db)
        required = {
            "expected_source_version",
            "patch_applicability",
            "combined_patch_result",
            "syntax_without_execution",
            "ruff",
            "bandit",
        }
        checks = checked.validation.get("checks", [])
        if checked.validation.get("state") != "applicable_not_behaviorally_tested" or any(
            not any(check["check"] == name and check["status"] == "passed" for check in checks) for name in required
        ):
            raise HTTPException(409, "Removal must pass fresh source and static checks before publishing a review PR")
        change = repositories.propose(
            connection_id,
            repositories.ChangeRequest(
                title="Review proposed unused-code removal",
                base_branch=scan.configuration["branch"],
                expected_commit=scan.provenance["commit"],
                files=patch.modified_files,
            ),
            request,
            db,
        )
        published = DeadCodeRepositoryPublication(patch_id=patch_id, change_id=change["id"])
        db.add(published)
        try:
            db.commit()
        except __import__("sqlalchemy").exc.IntegrityError:
            db.rollback()
            published = db.get(DeadCodeRepositoryPublication, patch_id)
            if not published:
                raise HTTPException(409, "Another approval is preparing this removal") from None
    proposal = repositories.get_change(published.change_id, request, db)
    return repositories.approve(
        published.change_id,
        repositories.ApproveChange(approved=True, approval_hash=proposal["approval_hash"]),
        request,
        db,
    )
