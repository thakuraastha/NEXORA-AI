from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from backend.core.database import get_db
from backend.core.security import admin, content_hash
from backend.models.tables import Project, CodeReview, PipelineRun, Deployment, Diagnosis
from backend.schemas.requests import ProjectCreate, ProjectUpdate, ApproveRequest

router = APIRouter(prefix="/api/projects", tags=["Projects"])


def fetch(db, project_id):
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "Project not found")
    return project


def serialize(project):
    return {
        **{c.name: getattr(project, c.name) for c in project.__table__.columns},
        "content_hash": content_hash(project.files),
    }


@router.post("", status_code=201)
def create(body: ProjectCreate, db: Session = Depends(get_db)):
    p = Project(name=body.project_name, description=body.description, prompt=body.prompt, template=body.template)
    db.add(p)
    db.commit()
    return serialize(p)


@router.get("")
def listing(db: Session = Depends(get_db)):
    return [serialize(p) for p in db.scalars(select(Project).order_by(Project.id.desc()))]


@router.get("/{project_id}")
def detail(project_id: int, db: Session = Depends(get_db)):
    return serialize(fetch(db, project_id))


@router.post("/{project_id}/approve", dependencies=[Depends(admin)])
def approve(project_id: int, body: ApproveRequest, db: Session = Depends(get_db)):
    p = fetch(db, project_id)
    if not p.files or body.content_hash != content_hash(p.files):
        raise HTTPException(409, "Content changed or no generated files; review again")
    p.approved_hash = body.content_hash
    db.commit()
    return {"approved": True, "content_hash": p.approved_hash}


@router.patch("/{project_id}", dependencies=[Depends(admin)])
def edit(project_id: int, body: ProjectUpdate, db: Session = Depends(get_db)):
    project = fetch(db, project_id)
    if body.project_name is not None:
        project.name = body.project_name
    if body.description is not None:
        project.description = body.description
    db.commit()
    return serialize(project)


@router.delete("/{project_id}", dependencies=[Depends(admin)], status_code=204)
def remove(project_id: int, db: Session = Depends(get_db)):
    project = fetch(db, project_id)
    # Preserve operational history while unlinking the deleted draft/source project.
    for model in [CodeReview, PipelineRun, Deployment, Diagnosis]:
        db.execute(update(model).where(model.project_id == project_id).values(project_id=None))
    db.delete(project)
    db.commit()


@router.get("/{project_id}/journey")
def journey(project_id: int, db: Session = Depends(get_db)):
    from backend.core.security import content_hash
    from backend.services.github_service import GitHubService
    from backend.services.kubernetes_service import KubernetesService, healthy
    from backend.models.tables import OperationReceipt, PipelineRun
    from sqlalchemy import select
    import re

    project = fetch(db, project_id)
    exact = bool(project.files) and project.approved_hash == content_hash(project.files)
    result = {
        "project_id": project_id,
        "name": project.name,
        "generation": "saved" if project.files else "not generated",
        "review": "approved exact source" if exact else "review required",
        "pull_request": project.repository_url or None,
        "ci": "not yet linked",
        "release": "not yet linked",
        "monitoring": "not yet linked",
        "errors": [],
    }
    if not project.repository_url:
        return result
    try:
        gh = GitHubService()
        prefix = f"https://github.com/{gh.repo}/pull/"
        number = project.repository_url.removeprefix(prefix)
        if not project.repository_url.startswith(prefix) or not re.fullmatch(r"\d+", number):
            raise ValueError("Project pull request does not match configured repository")
        pr = gh.request("GET", f"pulls/{number}")
        if not pr.get("merged"):
            result["ci"] = (
                "pull request awaiting merge" if pr.get("state") == "open" else "pull request closed without merge"
            )
            return result
        sha = pr["merge_commit_sha"]
        result["commit_sha"] = sha
        result["image"] = f"ghcr.io/{gh.repo.lower()}:{sha}"
        runs = gh.request(
            "GET",
            "actions/workflows/ci.yml/runs",
            params={"head_sha": sha, "branch": "main", "event": "push", "per_page": 10},
        )["workflow_runs"]
        matching = [run for run in runs if run["head_sha"] == sha]
        if matching:
            run = matching[0]
            result["ci"] = run.get("conclusion") or run["status"]
            result["ci_url"] = run["html_url"]
        else:
            result["ci"] = "awaiting main CI"
        attempts = list(
            db.scalars(
                select(PipelineRun)
                .where(PipelineRun.image_reference == result["image"], PipelineRun.github_run_id.like("delivery:%"))
                .order_by(PipelineRun.id.desc())
            )
        )
        if attempts:
            attempt = attempts[0]
            result["release"] = attempt.status
            receipt = db.get(OperationReceipt, attempt.github_run_id)
            if receipt:
                result["release_result"] = receipt.result
        elif result["ci"] == "success":
            result["release"] = "inspect prepared deliveries for this SHA"
        try:
            current = KubernetesService().raw("nexora-app")
            images = [
                container["image"]
                for container in current["spec"]["template"]["spec"]["containers"]
                if container["name"] == "app"
            ]
            result["monitoring"] = (
                "running exact merged image"
                if images == [result["image"]] and healthy(current)
                else "merged image is not currently healthy on the cluster"
            )
        except Exception:
            result["errors"].append("Cluster evidence unavailable")
    except Exception:
        result["errors"].append("GitHub lineage unavailable; verify workspace connection")
    return result
