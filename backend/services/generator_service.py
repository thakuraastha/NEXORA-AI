import ast
from backend.core.config import ROOT, settings
from backend.core.security import editable_path, safe_path
from backend.services.ast_service import analyze
from backend.services.llm_service import complete_json

TEMPLATES = {
    "fastapi-basic": "fastapi-hello",
    "fastapi-hello": "fastapi-hello",
    "fastapi-tasks": "fastapi-tasks",
    "fastapi-notes": "fastapi-notes",
}


def validate_files(files):
    if not isinstance(files, dict) or len(files) > 30:
        raise ValueError("Expected a bounded map of generated files")
    for name, source in files.items():
        safe_path(name)
        if not isinstance(source, str) or len(source) > 200000:
            raise ValueError("Invalid file content")
        if name.endswith(".py"):
            try:
                ast.parse(source)
            except SyntaxError as exc:
                raise ValueError(f"{name}: {exc.msg}") from exc
    return files


def generate(prompt, template, model_name=None):
    selected = TEMPLATES.get(template)
    if selected is None:
        raise ValueError("Unsupported template")
    directory = ROOT / "templates" / selected
    files = {
        p.relative_to(directory).as_posix(): p.read_text()
        for p in directory.rglob("*")
        if p.is_file()
        and p.relative_to(directory).as_posix()
        in {
            "app/__init__.py",
            "app/main.py",
            "tests/test_main.py",
            "requirements.txt",
            "Dockerfile",
            ".dockerignore",
            "README.md",
            "pyproject.toml",
        }
    }
    mode = settings().generation_mode
    if mode == "llm":
        result = complete_json(
            'Customize this trusted FastAPI template for the request. Return {"files": {"app/main.py": "complete source", "tests/test_main.py": "complete tests"}}. Only return those two files, retain /health and /metrics instrumentation, use safe ordinary Python, no shell calls.',
            {"request": prompt, "files": {p: files[p] for p in ["app/main.py", "tests/test_main.py"]}},
            {
                "type": "object",
                "properties": {
                    "files": {
                        "type": "object",
                        "properties": {"app/main.py": {"type": "string"}, "tests/test_main.py": {"type": "string"}},
                        "required": ["app/main.py", "tests/test_main.py"],
                        "additionalProperties": False,
                    }
                },
                "required": ["files"],
                "additionalProperties": False,
            },
            **({"model_name": model_name} if model_name else {}),
        )
        updates = validate_files(result.get("files"))
        if not {"app/main.py", "tests/test_main.py"} <= updates.keys():
            raise ValueError("LLM must return application source and unit tests")
        for path in updates:
            editable_path(path)
            if path not in {"app/main.py", "tests/test_main.py"}:
                raise ValueError("LLM attempted to change a trusted support file")
        files.update(updates)
    elif mode != "template":
        raise ValueError("GENERATION_MODE must be llm or template")
    validate_files(files)
    tree = ast.parse(files["app/main.py"])
    has_health = any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "get"
        and n.args
        and isinstance(n.args[0], ast.Constant)
        and n.args[0].value == "/health"
        for n in ast.walk(tree)
    )
    has_metrics = any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "mount"
        and n.args
        and isinstance(n.args[0], ast.Constant)
        and n.args[0].value == "/metrics"
        for n in ast.walk(tree)
    )
    if not has_health or not has_metrics:
        raise ValueError("Generated app must retain /health and /metrics routes")
    reports = {p: analyze(s, p) for p, s in files.items() if p.endswith(".py")}
    return {
        "files": files,
        "validation": reports,
        "generation_mode": mode,
        "model_used": (model_name or settings().ollama_model) if mode == "llm" else None,
        "provider": "ollama" if mode == "llm" else None,
        "status": "review_required",
    }
