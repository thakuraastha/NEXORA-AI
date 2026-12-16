"""Reference implementation of spec web-task-board (benchmark self-check only; never shown to a model)."""

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, StrictBool, field_validator
from time import perf_counter

app = FastAPI(title="Task board")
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


class NewTask(BaseModel):
    title: str

    @field_validator("title")
    @classmethod
    def trimmed(cls, value):
        value = value.strip()
        if not 1 <= len(value) <= 120:
            raise ValueError("title must be 1-120 characters")
        return value


class Done(BaseModel):
    done: StrictBool


tasks: dict[int, dict] = {}
next_id = 1


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/")
def root():
    return FileResponse("web/index.html")


@app.get("/api/tasks")
def list_tasks():
    return list(tasks.values())


@app.post("/api/tasks", status_code=201)
def create_task(body: NewTask):
    global next_id
    task = {"id": next_id, "title": body.title, "done": False}
    tasks[next_id] = task
    next_id += 1
    return task


@app.patch("/api/tasks/{task_id}")
def update_task(task_id: int, body: Done):
    if task_id not in tasks:
        raise HTTPException(404, "Task not found")
    tasks[task_id]["done"] = body.done
    return tasks[task_id]


@app.delete("/api/tasks/{task_id}", status_code=204)
def delete_task(task_id: int):
    if tasks.pop(task_id, None) is None:
        raise HTTPException(404, "Task not found")
    return Response(status_code=204)
