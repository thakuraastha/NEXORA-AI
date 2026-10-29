from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from backend.core.database import initialize
from backend.api import projects, generator, analysis, pipelines, deployments, diagnostics, monitoring


@asynccontextmanager
async def lifespan(app):
    initialize()
    yield


app = FastAPI(title="NEXORA AI", version="1.0.0", lifespan=lifespan)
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

app.include_router(monitoring.router)
