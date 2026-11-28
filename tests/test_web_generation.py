"""Browser app contracts are checked before executing any generated source."""

import pytest
from backend.services.project_context import starter_files, routes
from backend.services.web_contract import validate_web
from backend.services.generator_service import generate, validate_routing_contract
from backend.core.config import settings
from tests.staged_model import staged


def test_browser_starter_has_connected_full_project():
    files = starter_files("fastapi-web")
    validate_web(files)
    validate_routing_contract(files)
    assert "GET /assets" in routes(files)
    assert "web/assets/app.js" in files and "COPY web ./web" in files["Dockerfile"]


@pytest.mark.parametrize(
    "reference", ["https://attacker.invalid/script.js", "/assets/missing.js", "/assets/../missing.js"]
)
def test_unapproved_or_missing_browser_dependencies_are_rejected(reference):
    files = starter_files("fastapi-web")
    files["web/index.html"] = f'<script src="{reference}"></script>'
    with pytest.raises(ValueError):
        validate_web(files)


def test_inline_script_cannot_bypass_javascript_syntax_checks():
    files = starter_files("fastapi-web")
    files["web/index.html"] += "<script>doSomething()</script>"
    with pytest.raises(ValueError, match="scripts"):
        validate_web(files)


def test_custom_browser_generation_requires_actual_frontend(monkeypatch):
    monkeypatch.setattr(settings(), "generation_mode", "llm")
    base = starter_files("fastapi-web")
    monkeypatch.setattr(
        "backend.services.generator_service.complete_json",
        staged(lambda *a, **kw: {"files": {p: base[p] for p in ["app/main.py", "tests/test_main.py"]}}),
    )
    with pytest.raises(ValueError, match="browser files"):
        generate("Build a browser timer with pause and reset", "fastapi-web")


def test_validation_harness_compiles_without_running_source():
    from backend.services.artifact_validation import HARNESS

    compile(HARNESS, "trusted-web-validation", "exec")


def test_model_repair_cannot_change_scope_or_trusted_dependencies(monkeypatch):
    monkeypatch.setattr(settings(), "generation_mode", "llm")
    base = starter_files("fastapi-web")
    names = ["app/main.py", "tests/test_main.py", "web/index.html", "web/assets/app.js", "web/assets/style.css"]
    good = {name: base[name] for name in names}
    calls = []

    def model(instruction, data, *args, **kwargs):
        calls.append(data)
        # The model can only answer for the file it is asked for; it is never asked
        # for requirements.txt. A broken first app/main.py triggers a per-file repair.
        if data["target_path"] == "app/main.py" and len(calls) == 1:
            return {"source": "def broken("}
        return {"source": good[data["target_path"]]}

    monkeypatch.setattr("backend.services.generator_service.complete_json", model)
    result = generate("Controlled bounded browser repair test", "fastapi-web")
    # The stylesheet is never requested from the model: it stays the trusted starter file.
    assert {c["target_path"] for c in calls} == set(names) - {"web/assets/style.css", "tests/test_main.py"}
    assert result["files"]["web/assets/style.css"] == base["web/assets/style.css"]
    assert calls[1]["target_path"] == "app/main.py" and "app/main.py line 1" in calls[1]["validation_feedback"]
    assert calls[0]["request"] == calls[1]["request"]
    assert calls[0]["approved_scope"] == calls[1]["approved_scope"]
    assert result["files"]["requirements.txt"] == base["requirements.txt"]
    assert result["timing"]["admission_attempts"] == 1


def test_model_repair_remains_bounded_and_keeps_admission_gate(monkeypatch):
    monkeypatch.setattr(settings(), "generation_mode", "llm")
    calls = []

    def model(*args, **kwargs):
        calls.append(True)
        return {"files": {"app/main.py": "def broken("}}

    monkeypatch.setattr("backend.services.generator_service.complete_json", staged(model))
    with pytest.raises(ValueError):
        generate("Controlled invalid browser repair test", "fastapi-web")
    # Three bounded attempts, each allowing one targeted retry of the failing file.
    assert len(calls) == 6


def test_static_checks_do_not_require_a_writable_ruff_cache(tmp_path, monkeypatch):
    from backend.services.ast_service import analyze

    blocked = tmp_path / "cache-is-a-file"
    blocked.write_text("not a directory")
    monkeypatch.setenv("RUFF_CACHE_DIR", str(blocked))
    result = analyze("x = 1\n")
    assert result["tools"]["ruff"]["status"] == "completed"
    assert result["valid"]


def test_inference_keeps_scope_but_bounds_duplicate_source_context(monkeypatch):
    from backend.services.project_context import routes

    monkeypatch.setattr(settings(), "generation_mode", "llm")
    base = starter_files("fastapi-web")
    seen = []

    def model(instruction, data, *args, **kwargs):
        seen.append(data)
        return {"files": base}

    monkeypatch.setattr("backend.services.generator_service.complete_json", staged(model))
    scope = {
        "features": [{"id": "browser", "description": "Trusted browser greeting", "routes": routes(base)}],
        "limitations": [],
        "approved_additions": [],
        "acceptance_checks": [],
        "references": [{"excerpt": "source evidence " * 2000}],
    }
    output = generate("Controlled bounded context browser test", "fastapi-web", scope=scope)
    assert seen[0]["approved_scope"]["features"] == scope["features"]
    assert "references" not in seen[0]["approved_scope"]
    refs = seen[0]["retrieved_context"]["references"]
    assert len(refs) <= 2 and all(len(r["excerpt"]) <= 900 for r in refs)
    assert output["scope"] == scope
