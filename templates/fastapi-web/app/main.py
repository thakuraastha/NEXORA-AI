from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from prometheus_client import Counter, Histogram, make_asgi_app
from time import perf_counter

app = FastAPI(title="NEXORA AI Generated API")
REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "path", "status"])
LATENCY = Histogram("http_request_duration_seconds", "Request latency", ["method", "path"])
app.mount("/metrics", make_asgi_app())
app.mount("/assets", StaticFiles(directory="web/assets"), name="assets")

@app.middleware("http")
async def metrics(request, call_next):
    """Measure bounded route labels and HTTP status."""
    start = perf_counter()
    response = await call_next(request)
    route = request.scope.get("route")
    path = getattr(route, "path", "unmatched")
    REQUESTS.labels(request.method, path, str(response.status_code)).inc()
    LATENCY.labels(request.method, path).observe(perf_counter() - start)
    return response

@app.get("/health")
def health():
    """Return application readiness."""
    return {"status": "ok"}

@app.get("/")
def root():
    """Serve the browser interface."""
    return FileResponse("web/index.html")


class GreetingRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)


@app.post("/api/greet")
def greet(body: GreetingRequest):
    """Return a greeting for the connected browser form."""
    return {"message": f"Hello, {body.name.strip() or 'developer'}!"}
