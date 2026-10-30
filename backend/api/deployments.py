from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from backend.core.database import get_db
from backend.core.security import admin
from backend.api.projects import fetch
from backend.models.tables import Deployment, RollbackEvent
from backend.schemas.requests import RollbackRequest, DeployRequest, DeliveryApproval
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


@router.post("/api/deliveries/{delivery_id}/approve", dependencies=[Depends(admin)])
def approve_delivery(delivery_id: int, body: DeliveryApproval, db: Session = Depends(get_db)):
    import fcntl
    from backend.core.config import ROOT
    from backend.models.tables import PipelineRun
    from backend.services.delivery_service import verify_delivery, report

    if body.approved is not True:
        raise HTTPException(422, "Explicit approval is required for this exact image")
    # Serializes approvals across server workers; durable receipt prevents replay after a crash.
    lock_path = ROOT / "data/delivery-approval.lock"
    lock_path.parent.mkdir(exist_ok=True)
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise HTTPException(409, "Another delivery approval is running") from exc
        key = f"delivery:{delivery_id}"
        if db.scalar(select(PipelineRun).where(PipelineRun.github_run_id == key)):
            raise HTTPException(409, "This delivery was already attempted; inspect its recorded result")
        gh = GitHubService()
        item = verify_delivery(gh, delivery_id, body.commit_sha)
        row = PipelineRun(
            github_run_id=key, commit_sha=body.commit_sha, image_reference=item["image"], status="locally_approved"
        )
        db.add(row)
        db.commit()
        try:
            report(gh, delivery_id, "in_progress", "Local administrator approved exact tested image; verifying rollout")
            result = external(lambda: deploy(KubernetesService(write=True), "nexora-app", item["image"], db))
            row.status = result["status"]
            row.completed_at = datetime.now(timezone.utc)
            db.commit()
        except Exception:
            row.status = "operation_error"
            row.completed_at = datetime.now(timezone.utc)
            db.commit()
            try:
                report(
                    gh, delivery_id, "error", "Local delivery errored; inspect NEXORA status/history before any retry"
                )
            except Exception:
                pass  # Durable local receipt remains authoritative if GitHub is unavailable.
            raise
        healthy = result["status"] == "healthy"
        response = {**result, "delivery_id": delivery_id, "github_status_synced": True}
        try:
            report(
                gh,
                delivery_id,
                "success" if healthy else "failure",
                "Local rollout verified healthy" if healthy else "Release failed; inspect local recovery result",
            )
        except Exception:
            response["github_status_synced"] = False
            response["warning"] = "Local result recorded; GitHub status update failed. Do not redeploy this request."
        if not healthy:
            raise HTTPException(502, detail=response)
        return response
