from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from sqlalchemy import select
from datetime import datetime
from backend.core.database import get_db
from backend.core.security import admin
from backend.api.projects import fetch
from backend.models.tables import PipelineRun
from backend.schemas.requests import TriggerRequest, PublishRequest
from backend.services.github_service import GitHubService

router = APIRouter(tags=["GitHub"])


@router.get("/api/pipelines")
def runs(db: Session = Depends(get_db)):
    gh = GitHubService()
    normalized = []
    for run in gh.runs():
        item = gh.normalize(run)
        row = db.scalar(select(PipelineRun).where(PipelineRun.github_run_id == str(run["id"])))
        if row is None:
            row = PipelineRun(github_run_id=str(run["id"]))
            db.add(row)
        row.commit_sha = item["commit_sha"]
        row.image_reference = item["image_reference"] or ""
        row.status = item["conclusion"] or item["status"]
        row.started_at = datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
        if run["status"] == "completed":
            row.completed_at = datetime.fromisoformat(run["updated_at"].replace("Z", "+00:00"))
        normalized.append(item)
    db.commit()
    return normalized


@router.get("/api/pipelines/{run_id}")
def run(run_id: int):
    return GitHubService().run(run_id)


@router.post("/api/pipelines/trigger", dependencies=[Depends(admin)], status_code=202)
def trigger(body: TriggerRequest, db: Session = Depends(get_db)):
    if body.project_id is not None:
        fetch(db, body.project_id)
    gh = GitHubService()
    gh.request("POST", f"actions/workflows/{body.workflow}/dispatches", json={"ref": "main"})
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
    result = GitHubService().publish(project, body)
    project.repository_url = result["pull_request_url"]
    db.commit()
    return result
