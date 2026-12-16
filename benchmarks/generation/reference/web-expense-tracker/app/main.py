"""Reference implementation of spec web-expense-tracker (benchmark self-check only; never shown to a model)."""


from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, Field
from time import perf_counter

app = FastAPI(title="web-expense-tracker")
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


class NewExpense(BaseModel):
    description: str = Field(min_length=1, max_length=100)
    amount: float = Field(gt=0, le=1000000)


expenses: dict[int, dict] = {}
counter = {"next": 1}


@app.post("/api/expenses", status_code=201)
def add_expense(body: NewExpense):
    key = counter["next"]
    counter["next"] += 1
    expenses[key] = {"id": key, **body.model_dump()}
    return expenses[key]


@app.get("/api/expenses")
def list_expenses():
    return list(expenses.values())


@app.get("/api/expenses/summary")
def summary():
    return {"count": len(expenses), "total": round(sum(e["amount"] for e in expenses.values()), 2)}


@app.delete("/api/expenses/{expense_id}", status_code=204)
def delete_expense(expense_id: int):
    if expenses.pop(expense_id, None) is None:
        missing("Expense")
    return Response(status_code=204)
