"""Small observed coding benchmark; not a general model-quality ranking."""

import json
from datetime import datetime, timezone
import time
import httpx
from backend.core.config import ROOT, settings
from backend.services.generator_service import validate_files, validate_generated_modules
from backend.services.project_context import starter_files
from backend.services.artifact_validation import validate_runtime

MODELS = ["qwen2.5-coder:1.5b", "qwen2.5-coder:3b", "qwen2.5-coder:0.5b"]
PROMPT = "Return Python source defining exactly normalize_names(names) and safe_divide(a, b). normalize_names strips strings, lowercases, drops empty names, removes duplicates preserving first order, and must not mutate the input list. safe_divide returns None when b is zero and a / b otherwise. No imports or side effects. Return JSON with a source string."
TESTS = """from app.solution import normalize_names, safe_divide

def test_names():
    values=[' Ada ', '', 'BOB', 'ada', 'bob', ' Eve ']
    original=list(values)
    assert normalize_names(values)==['ada','bob','eve']
    assert values==original
    assert normalize_names([])==[]

def test_divide():
    assert safe_divide(6,3)==2
    assert safe_divide(1,0) is None
    assert safe_divide(-5,2)==-2.5
"""


def run():
    cfg = settings()
    rows = []
    with httpx.Client(timeout=600) as client:
        for model in MODELS:
            start = time.perf_counter()
            row = {"model": model, "tasks": 1}
            try:
                response = client.post(
                    cfg.ollama_url + "/api/chat",
                    json={
                        "model": model,
                        "messages": [
                            {
                                "role": "system",
                                "content": "You are a precise Python coding assistant. Return only requested JSON.",
                            },
                            {"role": "user", "content": PROMPT},
                        ],
                        "format": {
                            "type": "object",
                            "properties": {"source": {"type": "string"}},
                            "required": ["source"],
                        },
                        "stream": False,
                        "keep_alive": "30s",
                        "options": {"temperature": 0, "num_predict": 700, "num_ctx": 4096},
                    },
                )
                response.raise_for_status()
                payload = response.json()
                source = json.loads(payload["message"]["content"])["source"]
                files = starter_files("fastapi-hello")
                files["app/solution.py"] = source
                files["tests/test_solution.py"] = TESTS
                validate_files(files)
                validate_generated_modules(files)
                row["generation_seconds"] = round(time.perf_counter() - start, 3)
                row["load_seconds"] = round(payload.get("load_duration", 0) / 1e9, 3)
                row["tokens"] = payload.get("eval_count")
                row["tokens_per_second"] = round(
                    payload.get("eval_count", 0) / max(payload.get("eval_duration", 1) / 1e9, 0.001), 2
                )
                runtime = validate_runtime(files)
                row["runtime"] = runtime
                row["passed_tasks"] = 1 if runtime["status"] == "passed" else 0
                row["source"] = source
            except Exception as exc:
                row.update(passed_tasks=0, error=type(exc).__name__)
            rows.append(row)
            client.post(cfg.ollama_url + "/api/generate", json={"model": model, "keep_alive": 0})
            print(
                json.dumps({key: value for key, value in row.items() if key not in {"source", "runtime"}}), flush=True
            )
    report = {
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "scope": "One two-function Python microtask bundle per model, same prompt, independent tests in restricted Kubernetes Jobs. Not a benchmark of arbitrary app generation or a global quality ranking.",
        "rows": rows,
    }
    record(report)
    return report


def record(report, folder=None):
    """Write a new timestamped report; earlier observations are never overwritten."""
    folder = folder or ROOT / "data/model-benchmarks"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target = folder / f"model-benchmarks-{stamp}.json"
    with target.open("x") as handle:  # "x": fails instead of replacing an existing report
        handle.write(json.dumps(report, indent=2))
    return target


if __name__ == "__main__":
    run()
