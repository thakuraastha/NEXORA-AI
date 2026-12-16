"""Reference implementation of spec api-due-dates (benchmark self-check only; never shown to a model)."""

import re
from datetime import date

from fastapi import FastAPI, HTTPException, Query
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, Field, field_validator
from time import perf_counter

app = FastAPI(title="api-due-dates")
REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "path", "status"])
LATENCY = Histogram("http_request_duration_seconds", "Request latency", ["method", "path"])
app.mount("/metrics", make_asgi_app())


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
    return {"message": "api-due-dates API"}


def missing(what="Record"):
    raise HTTPException(404, what + " not found")


class NewTask(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    due: str

    @field_validator("due")
    @classmethod
    def iso_date(cls, value):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError("due must be YYYY-MM-DD")
        date.fromisoformat(value)
        return value


tasks: dict[int, dict] = {}


@app.post("/tasks", status_code=201)
def create(body: NewTask):
    key = len(tasks) + 1
    tasks[key] = {"id": key, **body.model_dump(), "done": False}
    return tasks[key]


@app.get("/tasks")
def list_tasks():
    return list(tasks.values())


@app.get("/tasks/overdue")
def overdue(today: date = Query(...)):
    late = [t for t in tasks.values() if not t["done"] and date.fromisoformat(t["due"]) < today]
    return sorted(late, key=lambda t: (t["due"], t["id"]))


@app.post("/tasks/{task_id}/complete")
def complete(task_id: int):
    task = tasks.get(task_id) or missing("Task")
    task["done"] = True
    return task
