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
from backend.services.environments import PRODUCTION, require_staging_pass
from pydantic import BaseModel, StrictBool
from typing import Literal

router = APIRouter(tags=["Kubernetes"])


class ModelPower(BaseModel):
    enabled: StrictBool


@router.post("/api/deployments/ollama/power", dependencies=[Depends(admin)])
def model_power(body: ModelPower, db: Session = Depends(get_db)):
    from backend.models.tables import GenerationJob
    from backend.services.model_service import in_cluster_ollama

    if not in_cluster_ollama():
        raise HTTPException(409, "AI runs on the Mac's Ollama (OLLAMA_URL); it is not started or paused from NEXORA")

    if not body.enabled and db.scalar(
        select(GenerationJob).where(GenerationJob.status.in_(["queued", "running", "saving"]))
    ):
        raise HTTPException(409, "Finish or cancel the active generation before pausing models")
    kube = KubernetesService(write=True)
    external(
        lambda: kube.apps.patch_namespaced_deployment_scale(
            "ollama", kube.namespace, {"spec": {"replicas": 1 if body.enabled else 0}}, _request_timeout=10
        )
    )
    return {"state": "starting" if body.enabled else "paused", "enabled": body.enabled}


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
def listing(environment: Literal["staging", "production"] = "production"):
    return external(lambda: KubernetesService(environment=environment).deployments())


def columns(row):
    return {column.name: getattr(row, column.name) for column in row.__table__.columns}


def release_failures(db, deployment_ids):
    """{deployment id: failure record} for rejected application releases (rollback_service.failure_record)."""
    from backend.models.tables import OperationReceipt
    from backend.services.rollback_service import failure_receipt_id

    keys = {failure_receipt_id(i): i for i in deployment_ids if i is not None}
    if not keys:
        return {}
    return {keys[r.id]: r.result for r in db.scalars(select(OperationReceipt).where(OperationReceipt.id.in_(list(keys))))}


@router.get("/api/deployment-history")
def history(environment: Literal["staging", "production", "platform"] | None = None, db: Session = Depends(get_db)):
    # "platform" rows are NEXORA's own deploys (recorded by deploy_on_vm.sh via /api/platform-releases).
    query = select(Deployment)
    if environment:
        query = query.where(Deployment.environment == environment)
    rows = list(db.scalars(query.order_by(Deployment.id.desc()).limit(100)))
    failures = release_failures(db, [row.id for row in rows])
    # failure_class is null where no class was recorded (healthy, recovered, platform and older releases).
    return [{**columns(row), "failure_class": (failures.get(row.id) or {}).get("failure_class"),
             "failure": failures.get(row.id)} for row in rows]


@router.get("/api/rollback-history")
def rollbacks(db: Session = Depends(get_db)):
    rows = list(db.scalars(select(RollbackEvent).order_by(RollbackEvent.id.desc()).limit(100)))
    failures = release_failures(db, [row.deployment_id for row in rows])
    return [{**columns(row), "failure_class": (failures.get(row.deployment_id) or {}).get("failure_class"),
             "failure": failures.get(row.deployment_id)} for row in rows]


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
    if body.project_id is None:
        raise HTTPException(409, "Select a reviewed project before authorizing a direct release")
    from backend.api.workflow import require_runtime, verify_project_release
    from backend.services.preflight_service import preflight

    project = fetch(db, body.project_id)
    require_runtime(db, project)
    # Promotion rule: production only for an image whose exact digest passed staging.
    expected_digest = require_staging_pass(db, body.image) if body.environment == PRODUCTION else ""
    from backend.services.github_connections import project_service

    gh = project_service(db, body.project_id)
    gh.verify_image(body.image)
    verify_project_release(gh, project, body.image.rsplit(":", 1)[1])
    kube = KubernetesService(write=True, environment=body.environment)
    checks = preflight(gh, kube, name, body.image)
    if not checks["passed"]:
        raise HTTPException(409, detail={"message": "Deployment preflight failed", **checks})
    result = external(lambda: deploy(kube, name, body.image, db, body.project_id, expected_digest))
    if result["status"] != "healthy":  # deployment_failed, or fenced_out (another operation took over)
        raise HTTPException(502, detail=result)
    return result


@router.post("/api/deliveries/{delivery_id}/approve", dependencies=[Depends(admin)])
def approve_delivery(delivery_id: int, body: DeliveryApproval, db: Session = Depends(get_db)):
    import fcntl
    from backend.services.ci_runs import SNAPSHOTS

    SNAPSHOTS.forget("deliveries")  # the listing must show this action's outcome at once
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
        if body.project_id is not None:
            from backend.api.workflow import require_runtime, verify_project_release

            project = fetch(db, body.project_id)
            require_runtime(db, project)
            verify_project_release(gh, project, body.commit_sha)
        # Deliveries go to production: the same promotion rule applies on top of this approval.
        expected_digest = require_staging_pass(db, item["image"])
        from backend.services.preflight_service import preflight

        checks = preflight(gh, KubernetesService(write=True), "nexora-app", item["image"])
        if not checks["passed"]:
            raise HTTPException(409, detail={"message": "Deployment preflight failed", **checks})
        row = PipelineRun(
            github_run_id=key,
            commit_sha=body.commit_sha,
            image_reference=item["image"],
            status="locally_approved",
            project_id=body.project_id,
        )
        db.add(row)
        db.commit()
        try:
            report(gh, delivery_id, "in_progress", "Local administrator approved exact tested image; verifying rollout")
            result = external(
                lambda: deploy(
                    KubernetesService(write=True), "nexora-app", item["image"], db, body.project_id, expected_digest
                )
            )
            from backend.models.tables import OperationReceipt

            db.merge(OperationReceipt(id=key, result=result))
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


@router.post("/api/deployments/{name}/preflight", dependencies=[Depends(admin)])
def inspect_preflight(name: str, body: DeployRequest):
    from backend.services.preflight_service import preflight

    return preflight(GitHubService(), KubernetesService(write=True, environment=body.environment), name, body.image)


@router.post("/api/deliveries/{delivery_id}/reconcile", dependencies=[Depends(admin)])
def reconcile_delivery(delivery_id: int, db: Session = Depends(get_db)):
    import fcntl
    from backend.services.ci_runs import SNAPSHOTS

    SNAPSHOTS.forget("deliveries")  # the listing must show this action's outcome at once
    from backend.core.config import ROOT
    from backend.models.tables import PipelineRun
    from backend.services.delivery_service import report
    from backend.services.kubernetes_service import healthy

    with (ROOT / "data/delivery-approval.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise HTTPException(409, "Delivery is actively running") from exc
        row = db.scalar(select(PipelineRun).where(PipelineRun.github_run_id == f"delivery:{delivery_id}"))
        if row is None:
            raise HTTPException(404, "No local delivery attempt")
        kube = KubernetesService()
        current = external(lambda: kube.raw("nexora-app"))
        images = [
            container["image"]
            for container in current["spec"]["template"]["spec"]["containers"]
            if container["name"] == "app"
        ]
        if not healthy(current) or images != [row.image_reference]:
            raise HTTPException(
                409,
                "Requested image is not verified healthy. Inspect pods and recovery history; reconciliation never deploys or clears a cluster lock.",
            )
        # Repeatable status repair without repeating the cluster write.
        report(GitHubService(), delivery_id, "success", "Reconciled: exact requested image verified healthy")
        row.status = "healthy"
        row.completed_at = datetime.now(timezone.utc)
        db.commit()
        return {"status": "healthy", "delivery_id": delivery_id, "image": row.image_reference, "reconciled": True}


@router.post("/api/deployments/{name}/recover-lock", dependencies=[Depends(admin)])
def recover_lock(name: str, expected_uid: str, expected_image: str):
    import fcntl
    from backend.core.config import ROOT
    from backend.services.kubernetes_service import healthy

    with (ROOT / "data/cluster-operation.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise HTTPException(409, "A local operation is active; lock cannot be cleared") from exc
        kube = KubernetesService(write=True)
        current = kube.raw(name)
        if not healthy(current) or [
            c["image"] for c in current["spec"]["template"]["spec"]["containers"] if c["name"] == "app"
        ] != [expected_image]:
            raise HTTPException(409, "Recovery requires the exact expected image to be healthy")
        lease = kube.coordination.read_namespaced_lease("nexora-operation-lock", kube.namespace, _request_timeout=10)
        installation = ROOT / "data/controller-id"
        if (
            not installation.exists()
            or lease.metadata.uid != expected_uid
            or lease.spec.holder_identity != installation.read_text().strip() + ":" + name
        ):
            raise HTTPException(409, "Lock identity does not match this installation and expected deployment")
        kube.coordination.delete_namespaced_lease(
            "nexora-operation-lock",
            kube.namespace,
            body={"preconditions": {"uid": expected_uid, "resourceVersion": lease.metadata.resource_version}},
            _request_timeout=10,
        )
        return {"status": "lock_recovered", "deployment": name, "image": expected_image}


@router.get("/api/deployments/{name}/operation-lock", dependencies=[Depends(admin)])
def operation_lock(name: str):
    from kubernetes.client.exceptions import ApiException

    kube = KubernetesService(write=True)
    try:
        lock = kube.coordination.read_namespaced_lease("nexora-operation-lock", kube.namespace, _request_timeout=10)
        return {"uid": lock.metadata.uid, "holder": lock.spec.holder_identity, "deployment": name}
    except ApiException as exc:
        if exc.status == 404:
            return {"uid": None, "message": "No operation lock exists"}
        raise
