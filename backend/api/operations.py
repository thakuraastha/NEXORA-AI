"""Local operations tools. Backup content is available only to an operator."""

import hashlib
import json
import sqlite3
import uuid
from pathlib import Path
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, Header
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from backend.core.database import get_db
from backend.core.config import ROOT, settings
from backend.core.security import admin
from backend.models.tables import AuditEvent, TraceSpan

router = APIRouter(tags=["Operations"])


@router.get("/api/operations/topology")
def topology():
    from backend.services.kubernetes_service import KubernetesService
    import httpx

    cfg = settings()
    result = {
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "execution": "Kubernetes workloads",
        "components": [],
        "nodes": [],
        "links": {
            "Studio": "http://127.0.0.1:8501",
            "Grafana": cfg.grafana_url,
            "Prometheus targets": "http://127.0.0.1:19090/targets",
            "Repository CI": f"https://github.com/{cfg.github_repository}/actions/workflows/ci.yml",
            "Repository CD": f"https://github.com/{cfg.github_repository}/actions/workflows/deploy.yml",
        },
    }
    try:
        kube = KubernetesService()
        result["workloads"] = kube.deployments()
        result["nodes"] = [
            {
                "name": node.metadata.name,
                "runtime": node.status.node_info.container_runtime_version,
                "kubernetes": node.status.node_info.kubelet_version,
            }
            for node in kube.core.list_node(_request_timeout=8).items
        ]
    except Exception:
        result["workloads"] = []
        result["cluster_error"] = "Kubernetes evidence unavailable"
    for name, url in [
        ("Ollama", cfg.ollama_url + "/api/tags"),
        ("Prometheus", cfg.prometheus_url + "/-/ready"),
        ("Grafana", "http://nexora-monitoring-grafana.monitoring.svc/api/health"),
    ]:
        if name == "Ollama":
            from backend.services.model_service import models_paused

            if models_paused():
                result["components"].append({"component": name, "status": "paused to save resources"})
                continue
        try:
            response = httpx.get(url, timeout=5)
            result["components"].append(
                {
                    "component": name,
                    "status": "healthy" if response.status_code == 200 else "failed",
                    "http_status": response.status_code,
                }
            )
        except httpx.HTTPError:
            result["components"].append({"component": name, "status": "unavailable"})
    return result


@router.get("/api/research/results")
def research_results():
    """The recorded chaos and research-baseline results (docs/research/results.json), served as measured."""
    path = ROOT / "docs/research/results.json"
    if not path.is_file():
        return {"status": "not_recorded", "reports": []}
    return {"status": "recorded", **json.loads(path.read_text())}


@router.get("/api/experiments/latest")
def experiment_results():
    path = ROOT / "data/experiments/latest.json"
    if not path.exists():
        return {"status": "not_run", "detail": "No completed observed ablation run is recorded"}
    return {"status": "observed", **json.loads(path.read_text())}


@router.get("/api/operations/targets")
def targets():
    cfg = settings()
    return {
        "api_p95_seconds": cfg.api_latency_target_seconds,
        "generation_p95_seconds": cfg.generation_target_seconds,
        "error_rate": 0.05,
        "window_minutes": 5,
        # Fluent Bit ships NEXORA's logs to Cloud Logging; no separate tracing backend is deployed (request traces
        # are kept by NEXORA itself, /api/traces).
        "logs_url": cfg.grafana_logs_url,
    }


@router.get("/api/traces/{trace_id}")
def trace(trace_id: str, db: Session = Depends(get_db)):
    from backend.core.telemetry import valid_request_id

    if not valid_request_id(trace_id):
        raise HTTPException(422, "Invalid trace ID")
    return list(db.scalars(select(TraceSpan).where(TraceSpan.trace_id == trace_id).order_by(TraceSpan.id).limit(200)))


@router.get("/api/audit", dependencies=[Depends(admin)])
def audit(db: Session = Depends(get_db)):
    return list(db.scalars(select(AuditEvent).order_by(AuditEvent.id.desc()).limit(200)))


DIRECTORY = ROOT / "data/backups"


def metadata(identifier):
    if len(identifier) != 32 or any(c not in "0123456789abcdef" for c in identifier):
        raise HTTPException(422, "Invalid backup ID")
    path = DIRECTORY / (identifier + ".json")
    if not path.exists():
        raise HTTPException(404, "Backup not found")
    return json.loads(path.read_text())


@router.get("/api/backups", dependencies=[Depends(admin)])
def backups():
    return [json.loads(p.read_text()) for p in sorted(DIRECTORY.glob("*.json"), reverse=True)]


@router.post("/api/backups", dependencies=[Depends(admin)], status_code=201)
def backup():
    from sqlalchemy.engine import make_url

    url = make_url(settings().database_url)
    if url.drivername != "sqlite" or not url.database or url.database == ":memory:":
        raise HTTPException(409, "This backup tool requires a file-backed SQLite database")
    DIRECTORY.mkdir(mode=0o700, parents=True, exist_ok=True)
    identifier = uuid.uuid4().hex
    target = DIRECTORY / (identifier + ".sqlite")
    import os

    os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    try:
        with (
            sqlite3.connect(f"file:{Path(url.database).resolve()}?mode=ro", uri=True) as source,
            sqlite3.connect(target) as destination,
        ):
            source.backup(destination)
            if destination.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Backup integrity check failed")
        target.chmod(0o600)
        result = {
            "id": identifier,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "bytes": target.stat().st_size,
            "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
            "contents": "SQLite projects, source, reviews, jobs, release history and audit; excludes credentials and external model/vector files",
        }
        (DIRECTORY / (identifier + ".json")).write_text(json.dumps(result))
        return result
    except Exception:
        target.unlink(missing_ok=True)
        raise


@router.get("/api/backups/{identifier}/download", dependencies=[Depends(admin)])
def download(identifier: str):
    item = metadata(identifier)
    path = DIRECTORY / (identifier + ".sqlite")
    if hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
        raise HTTPException(409, "Backup checksum mismatch")
    return FileResponse(path, filename="nexora-backup-" + identifier + ".sqlite", media_type="application/octet-stream")


@router.get("/api/access")
def access(authorization: str = Header(default="")):
    from backend.core.security import identity

    from backend.core.tenancy import current

    actor, role = identity(authorization)
    principal = current.get()
    # platform: False for registered workspace accounts, whose Studio menu then hides platform-only pages.
    return {"actor": actor, "role": role, "platform": principal.platform if principal is not None else True}


@router.get("/api/traces")
def recent_traces(start_ms: int | None = None, end_ms: int | None = None, db: Session = Depends(get_db)):
    from datetime import timedelta

    end = datetime.fromtimestamp(end_ms / 1000, timezone.utc) if end_ms else datetime.now(timezone.utc)
    start = datetime.fromtimestamp(start_ms / 1000, timezone.utc) if start_ms else end - timedelta(minutes=30)
    if start >= end or (end - start).total_seconds() > 86400:
        raise HTTPException(422, "Choose a time window up to 24 hours")
    return list(
        db.scalars(
            select(TraceSpan)
            .where(TraceSpan.created_at >= start, TraceSpan.created_at <= end)
            .order_by(TraceSpan.duration_seconds.desc())
            .limit(100)
        )
    )


@router.get("/api/traces/{trace_id}/logs")
def trace_logs(trace_id: str):
    from backend.core.security import redact
    from backend.core.telemetry import valid_request_id

    if not valid_request_id(trace_id):
        raise HTTPException(422, "Invalid trace ID")
    path = ROOT / "data/runtime/backend.log"
    if not path.exists():
        return {"lines": [], "message": "Local runtime log unavailable in this deployment"}
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - 2_000_000))
        lines = stream.read().decode(errors="replace").splitlines()
    return {
        "lines": [redact(line) for line in lines if trace_id in line][-200:],
        "message": "Recent local log window, filtered by request ID",
    }
