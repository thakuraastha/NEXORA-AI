"""Reference implementation of spec web-feedback-ratings (benchmark self-check only; never shown to a model)."""


from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, Field
from time import perf_counter

app = FastAPI(title="web-feedback-ratings")
REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "path", "status"])
LATENCY = Histogram("http_request_duration_seconds", "Request latency", ["method", "path"])
app.mount("/metrics", make_asgi_app())
app.mount("/assets", StaticFiles(directory="web/assets"), name="assets")


@app.middleware("http")
async def metrics(request, call_next):
    start = perf_counter()
    response = await call_next(request)
    path = getattr(request.scope.get("route"), "path", "unmatched")
    REQUESTS.labels(request.method, path, str(response.status_code)).inc()
    LATENCY.labels(request.method, path).observe(perf_counter() - start)
    return response


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/")
def root():
    return FileResponse("web/index.html")


def missing(what="Record"):
    raise HTTPException(404, what + " not found")


class NewFeedback(BaseModel):
    rating: int = Field(ge=1, le=5)
    comment: str = Field(default="", max_length=500)


feedback: dict[int, dict] = {}


@app.post("/api/feedback", status_code=201)
def submit(body: NewFeedback):
    key = len(feedback) + 1
    feedback[key] = {"id": key, **body.model_dump()}
    return feedback[key]


@app.get("/api/feedback")
def list_feedback():
    return list(feedback.values())


@app.get("/api/feedback/stats")
def stats():
    ratings = [item["rating"] for item in feedback.values()]
    return {"count": len(ratings), "average": round(sum(ratings) / len(ratings), 1) if ratings else None}
