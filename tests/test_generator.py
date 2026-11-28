import pytest
from backend.core.config import settings
from backend.services.generator_service import generate, validate_files
from backend.core.security import safe_path


@pytest.mark.parametrize("template", ["fastapi-hello", "fastapi-tasks", "fastapi-notes"])
def test_templates(template):
    old = settings().generation_mode
    settings().generation_mode = "template"
    try:
        output = generate("Create an API", template)
        assert output["generation_mode"] == "template"
        assert "tests/test_main.py" in output["files"]
        assert all(v["valid"] for v in output["validation"].values())
    finally:
        settings().generation_mode = old


@pytest.mark.parametrize("path", ["../escape", "/tmp/file", "a/../b", "a\\b"])
def test_paths(path):
    with pytest.raises(ValueError):
        safe_path(path)


def test_invalid_code():
    with pytest.raises(ValueError):
        validate_files({"app/main.py": "def broken("})


def test_llm_cannot_modify_infra(monkeypatch):
    monkeypatch.setattr(settings(), "generation_mode", "llm")
    monkeypatch.setattr(
        "backend.services.generator_service.complete_json",
        lambda *a, **kw: {"files": {"app/main.py": "pass", "tests/test_main.py": "pass", "Dockerfile": "malicious"}},
    )
    with pytest.raises(ValueError):
        generate("Create API", "fastapi-hello")
