"""Reference implementation of spec web-recipe-browser (benchmark self-check only; never shown to a model)."""


from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, Field, field_validator
from time import perf_counter

app = FastAPI(title="web-recipe-browser")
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


class NewRecipe(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    ingredients: list[str] = Field(min_length=1, max_length=30)

    @field_validator("ingredients")
    @classmethod
    def non_empty(cls, value):
        if any(not item.strip() for item in value):
            raise ValueError("ingredients must be non-empty")
        return value


recipes: dict[int, dict] = {}


@app.post("/api/recipes", status_code=201)
def add_recipe(body: NewRecipe):
    key = len(recipes) + 1
    recipes[key] = {"id": key, **body.model_dump()}
    return recipes[key]


@app.get("/api/recipes")
def list_recipes():
    return list(recipes.values())


@app.get("/api/recipes/{recipe_id}")
def read_recipe(recipe_id: int):
    return recipes.get(recipe_id) or missing("Recipe")
