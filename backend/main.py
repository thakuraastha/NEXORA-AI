from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from backend.core.database import initialize
from backend.core.telemetry import instrument
from backend.api import (
    projects,
    generator,
    analysis,
    pipelines,
    deployments,
    diagnostics,
    incidents,
    healing,
    gitops,
    observability,
    studio,
    monitoring,
    operations,
    deadcode,
    workflow,
    repositories,
    github_account,
    security_scans,
    platform_releases,
    auth,
    acceptance,
)


@asynccontextmanager
async def lifespan(app):
    from backend.core.database import get_db
    from backend.core.telemetry import json_server_logs

    json_server_logs()

    if get_db not in app.dependency_overrides:
        initialize()
    from backend.services.job_service import start_worker

    from backend.core.database import get_db

    if get_db not in app.dependency_overrides:
        start_worker()
        from backend.services.deadcode.scans import recover_scans
        from backend.core.database import SessionLocal

        recover_scans(SessionLocal)
        from backend.services import lifecycle_recovery, recovery_sweep, validation_runs

        # Startup pass, then periodic: journaled release outcomes, and rollbacks a dead process left "attempting".
        recovery_sweep.start()
        # Releases a restart interrupted become recoverable (never repeated); stuck healing runs are swept.
        lifecycle_recovery.sweep(SessionLocal, startup=True)
        validation_runs.start_worker()
        import threading
        from backend.services.rag_service import warm_retrieval

        # First diagnosis after a restart would otherwise pay ~20 s to load embeddings.
        threading.Thread(target=warm_retrieval, daemon=True, name="nexora-rag-warmup").start()
        from backend.core.config import settings as current_settings

        if current_settings().watchdog_enabled:
            from backend.services import watchdog

            watchdog.start()
    from backend.core.metrics_bridge import start_bridge

    bridge = start_bridge() if get_db not in app.dependency_overrides else None
    try:
        yield
    finally:
        if bridge:
            bridge.set()


app = FastAPI(title="NEXORA AI", version="1.0.0", lifespan=lifespan)

instrument(app)
app.include_router(auth.router)
app.include_router(projects.router)


@app.exception_handler(ValueError)
async def value_error(request: Request, exc: ValueError):
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.get("/health")
def health():
    return {"status": "ok", "service": "NEXORA AI"}


app.include_router(generator.router)
app.include_router(analysis.router)

app.include_router(pipelines.router)

app.include_router(deployments.router)

app.include_router(diagnostics.router)
app.include_router(incidents.router)
app.include_router(healing.router)
app.include_router(gitops.router)
app.include_router(observability.router)

app.include_router(monitoring.router)

app.include_router(operations.router)

app.include_router(deadcode.router)
app.include_router(workflow.router)
app.include_router(acceptance.router)
app.include_router(repositories.router)
app.include_router(github_account.router)
app.include_router(security_scans.router)
app.include_router(platform_releases.router)

app.include_router(studio.router)
