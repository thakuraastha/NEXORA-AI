"""GitOps status: is the live cluster configuration identical to Git (Argo CD's comparison)?"""
from fastapi import APIRouter, Depends, HTTPException

from backend.core.security import admin

router = APIRouter(tags=["GitOps"], dependencies=[Depends(admin)])
APPLICATION = "nexora-cluster-config"


def application():
    import os

    from kubernetes import client, config

    if not os.getenv("KUBERNETES_SERVICE_HOST"):
        raise HTTPException(503, "GitOps status is available in the cluster deployment")
    config.load_incluster_config()
    return client.CustomObjectsApi().get_namespaced_custom_object(
        "argoproj.io", "v1alpha1", "argocd", "applications", APPLICATION, _request_timeout=10)


def summarize(app):
    status = app.get("status", {})
    sync = status.get("sync", {})
    drifted = [
        {"kind": r.get("kind"), "namespace": r.get("namespace", ""), "name": r.get("name"), "status": r.get("status")}
        for r in status.get("resources", []) if r.get("status") != "Synced"
    ]
    return {"application": APPLICATION, "sync_status": sync.get("status", "Unknown"),
            "git_revision": sync.get("revision", ""), "health": status.get("health", {}).get("status", "Unknown"),
            "compared_at": status.get("reconciledAt"), "drifted_resources": drifted,
            "conditions": [c.get("message", "")[:300] for c in status.get("conditions", [])]}


@router.get("/api/gitops/status")
def gitops_status():
    try:
        return summarize(application())
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, f"Argo CD status unavailable ({type(exc).__name__})") from exc
