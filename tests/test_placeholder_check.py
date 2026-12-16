"""SD-6: generated code with placeholder, stubbed or hardcoded output is rejected statically."""

import pytest

from backend.services.ast_service import analyze

HEADER = 'from fastapi import FastAPI\napp = FastAPI()\n'


def placeholders(source, path="app/main.py"):
    report = analyze(source, path, tools=False)
    return report, [(i["line"], i["description"]) for i in report["issues"] if i["category"] == "placeholder"]


@pytest.mark.parametrize(
    "body",
    ["    pass\n", "    ...\n", "    raise NotImplementedError\n", '    """Create a task."""\n    raise NotImplementedError("later")\n'],
)
def test_stub_function_bodies_are_rejected_with_file_and_line(body):
    source = HEADER + '@app.post("/tasks")\ndef create_task(task: dict):\n' + body
    report, found = placeholders(source)
    assert found == [(4, "create_task has no implementation: its body is only pass, ... or raise NotImplementedError")]
    issue = next(i for i in report["issues"] if i["category"] == "placeholder")
    assert issue["file"] == "app/main.py" and issue["severity"] == "error"
    assert report["valid"] is False


def test_partial_stubs_inside_a_function_are_rejected():
    source = HEADER + (
        '@app.get("/tasks/{task_id}")\n'
        "def get_task(task_id: int):\n"
        '    """Read one task."""\n'
        "    if task_id > 10:\n"
        "        ...\n"
        "    if task_id < 0:\n"
        '        raise NotImplementedError("negative ids")\n'
        '    return {"id": task_id}\n'
    )
    _, found = placeholders(source)
    assert [line for line, _ in found] == [7, 9]
    assert "bare ... placeholder" in found[0][1] and "raises NotImplementedError" in found[1][1]


def test_placeholder_markers_in_comments_and_strings_are_rejected():
    source = HEADER + (
        "# TODO: persist tasks\n"
        "tasks = []  # FIXME\n"
        '@app.get("/tasks/{task_id}")\n'
        "def get_task(task_id: int):\n"
        '    """Read one task."""\n'
        '    return {"id": task_id, "title": "placeholder"}\n'
        '@app.get("/report")\n'
        "def report():\n"
        '    """Summarise tasks."""\n'
        '    return {"summary": "Not implemented yet"}\n'
        "def total(items):\n"
        '    """Implement this calculation."""\n'
        "    return len(items)\n"
    )
    report, found = placeholders(source)
    assert [line for line, _ in found] == [3, 4, 8, 12, 14]
    assert "'TODO:'" in found[0][1] and "'FIXME'" in found[1][1] and "comment" in found[0][1]
    assert all("string literal" in text for _, text in found[2:])
    assert not report["valid"]


def test_route_returning_a_constant_regardless_of_input_is_rejected():
    source = HEADER + (
        '@app.get("/tasks/{task_id}")\n'
        "def get_task(task_id: int):\n"
        '    """Read one task."""\n'
        '    return {"id": 1, "title": "Buy milk", "done": False}\n'
        '@app.post("/convert")\n'
        "def convert(amount: float, currency: str = \"EUR\"):\n"
        '    """Convert an amount."""\n'
        "    if True:\n"
        '        return {"result": 42.0}\n'
        "    return None\n"
    )
    _, found = placeholders(source)
    assert found == [
        (4, "route handler get_task returns a hardcoded constant and never uses its inputs (task_id), so the response cannot depend on the request"),
        (8, "route handler convert returns a hardcoded constant and never uses its inputs (amount, currency), so the response cannot depend on the request"),
    ]


def test_legitimate_code_is_not_reported():
    source = (
        "from abc import ABC, abstractmethod\n"
        "from typing import Protocol\n"
        "from fastapi import Depends, FastAPI, Query, Request\n"
        "from fastapi.responses import HTMLResponse, Response\n"
        "from pydantic import BaseModel, Field\n"
        "app = FastAPI()\n"
        'STATUSES = ["TODO", "DOING", "DONE"]  # Todo list states\n'
        "todos: dict[int, dict] = {}\n"
        "class NotFound(Exception):\n"
        "    pass\n"
        "class Store(Protocol):\n"
        "    def get(self, key: str) -> dict: ...\n"
        "class Base(ABC):\n"
        "    @abstractmethod\n"
        "    def run(self):\n"
        '        """Subclasses implement this."""\n'
        "        raise NotImplementedError\n"
        "class Todo(BaseModel):\n"
        "    title: str = Field(..., min_length=1)\n"
        '    status: str = "TODO"\n'
        "def user():\n"
        '    """Resolve the caller."""\n'
        '    return "demo"\n'
        '@app.get("/health")\n'
        "def health():\n"
        '    """Readiness."""\n'
        '    return {"status": "ok"}\n'
        '@app.get("/")\n'
        "def root():\n"
        '    """Form page."""\n'
        '    return HTMLResponse("<input name=\\"title\\" placeholder=\\"Title\\">")\n'
        '@app.get("/meta")\n'
        "def meta(request: Request, _user: str = Depends(user)):\n"
        '    """Static form metadata."""\n'
        '    return {"placeholder": "Title", "version": 1}\n'
        '@app.get("/todos")\n'
        "def list_todos(status: str = Query(None)):\n"
        '    """List to-do items."""\n'
        "    return [t for t in todos.values() if status is None or t[\"status\"] == status]\n"
        '@app.delete("/todos/{todo_id}", status_code=204)\n'
        "def delete_todo(todo_id: int):\n"
        '    """Delete one to-do item."""\n'
        "    try:\n"
        "        del todos[todo_id]\n"
        "    except KeyError:\n"
        "        pass\n"
        "    return Response(status_code=204)\n"
        "class Money:\n"
        "    def __eq__(self, other):\n"
        '        """Compare amounts."""\n'
        "        return NotImplemented\n"
    )
    report, found = placeholders(source)
    assert found == []
    assert not any(i["severity"] == "error" for i in report["issues"])


def test_starter_templates_and_platform_tests_pass_the_check():
    from backend.services.generator_service import TEMPLATES, platform_tests
    from backend.services.project_context import starter_files

    scope = {
        "acceptance_checks": [
            {"method": "POST", "path": "/tasks", "status": 201, "request_json": {"title": "a"}, "expected_json": {"title": "a"}}
        ]
    }
    for template in TEMPLATES:
        files = starter_files(template)
        files["tests/test_main.py"] = platform_tests(files, scope, template == "fastapi-web")
        for path, source in files.items():
            if path.endswith(".py"):
                assert placeholders(source, path)[1] == [], (template, path)


def test_placeholder_output_triggers_a_generation_repair(monkeypatch):
    from backend.core.config import settings
    from backend.services import generator_service
    from backend.services.project_context import starter_files

    monkeypatch.setattr(settings(), "generation_mode", "llm")
    generator_service._cache.clear()
    good = starter_files("fastapi-hello")
    stubbed = good["app/main.py"] + '\n\n@app.get("/api/greet/{name}")\ndef greet(name: str):\n    """Greet."""\n    pass\n'
    feedbacks = []

    def model(instruction, data, *args, **kwargs):
        feedbacks.append(data["validation_feedback"])
        main = good["app/main.py"] if any(feedbacks) else stubbed
        return {"source": main if data["target_path"] == "app/main.py" else good[data["target_path"]]}

    monkeypatch.setattr(generator_service, "complete_json", model)
    result = generator_service.generate("A greeting API please", "fastapi-hello")
    assert result["timing"]["admission_attempts"] == 2
    assert any(f and "app/main.py line" in f and "greet has no implementation" in f for f in feedbacks)
    assert all(report["valid"] for report in result["validation"].values())


def test_unrepaired_placeholder_blocks_approval_with_file_line_and_reason(client, monkeypatch):
    from backend.core.config import settings
    from backend.core.database import get_db
    from backend.core.security import content_hash
    from backend.main import app
    from backend.models.tables import Project

    monkeypatch.setattr(settings(), "generation_mode", "template")
    auth = {"Authorization": "Bearer test-secret"}
    from tests.generation_helpers import generate

    generated = generate(client, {"project_name": "stub-api", "prompt": "Create a task API", "template": "fastapi-tasks"},
                         auth).json()
    session = next(app.dependency_overrides[get_db]())
    project = session.get(Project, generated["project_id"])
    main = project.files["app/main.py"].replace(
        '    """List records held by this process."""\n    return list(items.values())\n',
        '    """List records held by this process."""\n    # TODO: read from storage\n    return list(items.values())\n',
    )
    assert main != project.files["app/main.py"]
    project.files = {**project.files, "app/main.py": main}
    session.commit()
    response = client.post(
        f"/api/projects/{project.id}/approve", json={"content_hash": content_hash(project.files)}, headers=auth
    )
    assert response.status_code == 409
    line = main.splitlines().index("    # TODO: read from storage") + 1
    assert f"app/main.py line {line}: comment contains the placeholder marker 'TODO:'" in response.json()["detail"]
