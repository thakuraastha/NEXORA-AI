"""Reference implementation of spec api-priority-tasks (benchmark self-check only; never shown to a model)."""

from fastapi import FastAPI, HTTPException, Query, Response
from prometheus_client import Counter, Histogram, make_asgi_app
from typing import Literal, Optional

from pydantic import BaseModel, Field, StrictBool
from time import perf_counter

app = FastAPI(title="Priority tasks")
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


Priority = Literal["low", "medium", "high"]


class NewTask(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    priority: Priority = "medium"


class TaskChange(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    priority: Optional[Priority] = None
    done: Optional[StrictBool] = None


tasks: dict[int, dict] = {}
next_id = 1


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/")
def root():
    return {"message": "Priority tasks API"}


@app.post("/tasks", status_code=201)
def create_task(body: NewTask):
    global next_id
    tasks[next_id] = {"id": next_id, "title": body.title, "priority": body.priority, "done": False}
    next_id += 1
    return tasks[next_id - 1]


@app.get("/tasks")
def list_tasks(priority: Optional[Priority] = Query(None), done: Optional[bool] = Query(None)):
    return [
        task for task in tasks.values()
        if (priority is None or task["priority"] == priority) and (done is None or task["done"] == done)
    ]


@app.patch("/tasks/{task_id}")
def update_task(task_id: int, body: TaskChange):
    if task_id not in tasks:
        raise HTTPException(404, "Task not found")
    tasks[task_id].update(body.model_dump(exclude_none=True))
    return tasks[task_id]


@app.delete("/tasks/{task_id}", status_code=204)
def delete_task(task_id: int):
    if tasks.pop(task_id, None) is None:
        raise HTTPException(404, "Task not found")
    return Response(status_code=204)
