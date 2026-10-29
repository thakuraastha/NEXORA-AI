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
