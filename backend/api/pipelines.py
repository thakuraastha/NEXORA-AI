from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from sqlalchemy import select
from backend.core.database import get_db
from backend.core.security import admin
from backend.api.projects import fetch
from backend.models.tables import PipelineRun
from backend.schemas.requests import TriggerRequest, PublishRequest
from backend.services.github_service import GitHubService

router = APIRouter(tags=["GitHub"])


@router.get("/api/pipelines")
def runs(include_not_run: bool = False, db: Session = Depends(get_db)):
    """Recent GitHub Actions runs. Runs that executed nothing (GitHub never started them, or a condition skipped
    them) have no result and are left out unless include_not_run=true."""
    from backend.services.ci_runs import executed

    from backend.services.ci_runs import SNAPSHOTS

    gh = GitHubService()
    found = SNAPSHOTS.get(("runs", getattr(gh, "repo", None), type(gh).__qualname__), gh.runs)
    return [gh.normalize(run) for run in (found if include_not_run else executed(found))]


@router.get("/api/pipelines/cloud-builds")
def cloud_builds():
    """Cloud Build's CI/CD result for each recent main commit it built (read from its GitHub check runs)."""
    return GitHubService().cloud_builds()


@router.get("/api/pipelines/verified")
def verified():
    """The newest decisive CI result on main (Cloud Build check run or an executed GitHub Actions run)."""
    result = GitHubService().verified_ci()
    return result or {"branch": "main", "conclusion": None, "detail": "No decisive CI result on recent main commits"}


@router.post("/api/pipelines/sync", dependencies=[Depends(admin)])
def sync(db: Session = Depends(get_db)):
    """Explicitly record GitHub runs; idempotent per GitHub run id, safe under concurrent calls."""
    from datetime import datetime
    from sqlalchemy.exc import IntegrityError

    def stamp(value):
        return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None

    gh = GitHubService()
    created = updated = 0
    for run in gh.runs():
        item = gh.normalize(run)
        values = {
            "commit_sha": item["commit_sha"],
            "image_reference": item["image_reference"] or "",
            "status": item["conclusion"] or item["status"],
            "started_at": stamp(run.get("created_at")),
            "completed_at": stamp(run.get("updated_at")) if run.get("status") == "completed" else None,
        }
        key = str(run["id"])
        for _ in range(2):
            row = db.scalar(select(PipelineRun).where(PipelineRun.github_run_id == key))
            if row is None:
                row = PipelineRun(github_run_id=key)
                db.add(row)
                created += 1
            else:
                updated += 1
            for name, value in values.items():
                if value is not None or name == "completed_at":
                    setattr(row, name, value)
            try:
                db.commit()
                break
            except IntegrityError:
                # Another request inserted the same run first; update its row instead.
                db.rollback()
                created -= 1
    return {"created": created, "updated": updated}


@router.get("/api/pipelines/{run_id}")
def run(run_id: int):
    return GitHubService().run(run_id)


@router.post("/api/pipelines/trigger", dependencies=[Depends(admin)], status_code=202)
def trigger(body: TriggerRequest, db: Session = Depends(get_db)):
    if body.project_id is not None:
        fetch(db, body.project_id)
    from backend.services.github_connections import project_service

    gh = project_service(db, body.project_id) if body.project_id is not None else GitHubService()
    branch = gh.request("GET", "").get("default_branch", "main")
    gh.request("POST", f"actions/workflows/{body.workflow}/dispatches", json={"ref": branch})
    event = PipelineRun(project_id=body.project_id, status="dispatch_requested")
    db.add(event)
    db.commit()
    return {
        "id": event.id,
        "status": "dispatch_requested",
        "message": "GitHub accepted dispatch; refresh runs to find the actual execution.",
    }


@router.post("/api/projects/{project_id}/publish", dependencies=[Depends(admin)], status_code=201)
def publish(project_id: int, body: PublishRequest, db: Session = Depends(get_db)):
    project = fetch(db, project_id)
    from backend.api.workflow import require_runtime

    require_runtime(db, project)
    from backend.services import approvals
    from backend.services.github_connections import project_service

    # Publication needs a recorded approval of exactly this content hash (not only the legacy column).
    approvals.require_source_approval(db, project, body.content_hash)
    result = project_service(db, project_id).publish(project, body)
    project.repository_url = result["pull_request_url"]
    db.commit()
    return result


@router.get("/api/deliveries")
def deliveries(db: Session = Depends(get_db)):
    from fastapi import HTTPException
    from backend.services.delivery_service import candidate, TASK, ENVIRONMENT

    from concurrent.futures import ThreadPoolExecutor
    from backend.services.ci_runs import SNAPSHOTS

    gh = GitHubService()

    def candidates():
        """GitHub's view of the recent deliveries, read in parallel (several requests per delivery)."""
        records = gh.request("GET", "deployments", params={"task": TASK, "environment": ENVIRONMENT, "per_page": 20})

        def one(delivery):
            try:
                return candidate(gh, delivery)
            except HTTPException:
                return None

        with ThreadPoolExecutor(max_workers=6) as pool:
            return [item for item in pool.map(one, records) if item is not None]

    result = []
    for item in SNAPSHOTS.get(("deliveries", getattr(gh, "repo", None), type(gh).__qualname__), candidates):
        item = dict(item)
        local = db.scalar(select(PipelineRun).where(PipelineRun.github_run_id == f"delivery:{item['delivery_id']}"))
        item["local_status"] = local.status if local else None
        item["started_at"] = local.started_at.isoformat() if local else None
        item["completed_at"] = local.completed_at.isoformat() if local and local.completed_at else None
        item["stage"] = {
            "healthy": "healthy",
            "deployment_failed": "failed",
            "operation_error": "needs reconciliation",
            "locally_approved": "deploying",
        }.get(item["local_status"], "awaiting approval" if item["state"] == "pending" else item["state"])
        from backend.models.tables import OperationReceipt

        receipt = db.get(OperationReceipt, f"delivery:{item['delivery_id']}")
        item["result"] = receipt.result if receipt else None
        if receipt and receipt.result.get("recovery", {}).get("status") == "recovered":
            item["stage"] = "failed → recovered"
        item["ci_stage"] = "CI passed"
        from backend.services import approvals

        item["approval"] = approvals.view(approvals.latest(db, approvals.DELIVERY, item["delivery_id"]))
        result.append(item)
    return result
