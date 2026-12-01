"""Release environments for the applications NEXORA deploys (not a second copy of the NEXORA platform).

Every environment-specific value lives here. An image reaches production only after the same image
digest was released to staging and passed its post-deploy checks (rollout readiness, the /health
smoke check and digest resolution); the operator approval gates on each release stay in force."""

import re
from dataclasses import dataclass, field
from fastapi import HTTPException
from sqlalchemy import select
from backend.core.config import settings

STAGING = "staging"
PRODUCTION = "production"
NAMES = (STAGING, PRODUCTION)
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")


@dataclass(frozen=True)
class Environment:
    name: str
    namespace: str
    replicas: int
    resources: dict = field(default_factory=dict)


def environment(name):
    cfg = settings()
    # Staging is sized to fit inside the nexora-staging ResourceQuota/LimitRange on the single VM.
    values = {
        STAGING: Environment(
            STAGING, cfg.staging_namespace, 1,
            {"requests": {"cpu": "50m", "memory": "64Mi"}, "limits": {"cpu": "250m", "memory": "256Mi"}},
        ),
        PRODUCTION: Environment(
            PRODUCTION, cfg.kube_namespace, 1,
            {"requests": {"cpu": "100m", "memory": "128Mi"}, "limits": {"cpu": "500m", "memory": "256Mi"}},
        ),
    }
    if name not in values:
        raise ValueError(f"Unknown release environment: {name}")
    return values[name]


def for_namespace(namespace):
    """The environment a namespace serves; empty for namespaces that are not release targets."""
    return next((name for name in NAMES if environment(name).namespace == namespace), "")


def running_digest(kube, name, image):
    """The single digest the deployment's current pods run for `image`; empty when it cannot be shown."""
    try:
        pods = kube.pods(name)
    except Exception:
        return ""
    digests = set()
    for pod in pods:
        if image not in pod.get("images", []):
            continue
        for container in pod.get("containers") or []:
            if container.get("name") == "app":
                found = DIGEST.search(container.get("imageID") or "")
                digests.add(found.group(0) if found else "")
    return digests.pop() if len(digests) == 1 else ""


def staging_pass(db, image):
    """The latest staging release of this exact image that passed its post-deploy checks with a digest."""
    from backend.models.tables import Deployment

    return db.scalar(
        select(Deployment)
        .where(
            Deployment.environment == STAGING,
            Deployment.image_reference == image,
            Deployment.status == "healthy",
            Deployment.image_digest != "",
        )
        .order_by(Deployment.id.desc())
    )


def require_staging_pass(db, image):
    """Promotion rule: refuse production unless this image passed staging; returns the staged digest."""
    staged = staging_pass(db, image)
    if staged is None:
        raise HTTPException(
            409,
            "Promotion refused: release this exact image to staging and pass its post-deploy checks first",
        )
    return staged.image_digest
