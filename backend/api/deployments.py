from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from backend.core.database import get_db
from backend.core.security import admin
from backend.api.projects import fetch
from backend.models.tables import Deployment, RollbackEvent
from backend.schemas.requests import RollbackRequest, DeployRequest
from backend.services.kubernetes_service import KubernetesService
from backend.services.rollback_service import rollback, deploy
from backend.services.github_service import GitHubService

router = APIRouter(tags=["Kubernetes"])


def external(call):
    try:
        return call()
    except (HTTPException, ValueError):
        raise
    except Exception as exc:
        raise HTTPException(
            503, f"Kubernetes request failed ({type(exc).__name__}); check connection and RBAC"
        ) from exc


@router.get("/api/deployments")
def listing():
    return external(lambda: KubernetesService().deployments())


@router.get("/api/deployment-history")
def history(db: Session = Depends(get_db)):
    return list(db.scalars(select(Deployment).order_by(Deployment.id.desc()).limit(100)))


@router.get("/api/rollback-history")
def rollbacks(db: Session = Depends(get_db)):
    return list(db.scalars(select(RollbackEvent).order_by(RollbackEvent.id.desc()).limit(100)))


@router.get("/api/deployments/{name}")
def detail(name: str):
    return external(lambda: KubernetesService.summarize(KubernetesService().raw(name)))


@router.get("/api/deployments/{name}/pods")
def pods(name: str):
    return external(lambda: KubernetesService().pods(name))


@router.post("/api/deployments/{name}/rollback", dependencies=[Depends(admin)])
def undo(name: str, body: RollbackRequest, db: Session = Depends(get_db)):
    result = external(lambda: rollback(KubernetesService(write=True), name, db, body.reason))
    if result["status"] != "recovered":
        raise HTTPException(502, detail=result)
    return result


@router.post("/api/deployments/{name}/release", dependencies=[Depends(admin)])
def release(name: str, body: DeployRequest, db: Session = Depends(get_db)):
    if body.project_id is not None:
        fetch(db, body.project_id)
    GitHubService().verify_image(body.image)
    result = external(lambda: deploy(KubernetesService(write=True), name, body.image, db, body.project_id))
    if result["status"] == "deployment_failed":
        raise HTTPException(502, detail=result)
    return result
