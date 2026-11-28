import ast
import copy
import json
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateTable
from backend.core.database import Base
from backend.core.security import redact, redact_tree
from backend.models.tables import Project, ArtifactCheck, ProjectGitHubBinding
from backend.services.rollback_service import contains_expected


@pytest.mark.parametrize("path", ["/api/projects", "/api/generate", "/api/generation-jobs", "/api/analyze", "/api/diagnose", "/api/fixes/suggest", "/api/generation-plans", "/api/generation-jobs/unknown/cancel", "/api/projects/1/chat"])
def test_default_admin_protects_all_write_routes(client, path):
    assert client.post(path, json={}, headers={}).status_code == 401


def test_redaction_preserves_python_and_redacts_structured_secrets():
    code = 'password: str\n\n@app.post("/login")\ndef login():\n    password = "hunter2"\n    return password\n'
    result = redact_tree({"source": code, "credentials": [{"password": "hunter2", "api_key": "example-value"}], "count": 3})
    assert '@app.post("/login")\ndef login():' in result["source"]
    ast.parse(result["source"])
    expression = "password = derive_password(body.password)\n"
    assert redact_tree({"source": expression})["source"] == expression
    assert "hunter2" not in json.dumps(result)
    assert result["credentials"][0]["password"] == "[REDACTED]"
    assert result["count"] == 3
    assert 'hunter2' not in redact('{"password": "hunter2"}')


def test_unconfigured_workspace_also_denies_writes(client, monkeypatch):
    from backend.core.config import settings
    monkeypatch.setattr(settings(), "admin_token", "")
    monkeypatch.setattr(settings(), "access_users_json", "{}")
    assert client.post("/api/projects", json={"project_name": "blocked"}, headers={}).status_code == 401


def test_model_truncation_is_explicit_and_payload_is_structurally_redacted(monkeypatch):
    import sys
    from types import SimpleNamespace
    from langchain_core.prompts import ChatPromptTemplate
    from backend.services import llm_service
    captured = {}

    class Pipeline:
        def invoke(self, data):
            captured["payload"] = json.loads(data["data"])
            return SimpleNamespace(content='{"incomplete":', response_metadata={"done_reason": "length"})

    class Prompt:
        def __or__(self, model):
            return Pipeline()

    monkeypatch.setattr(ChatPromptTemplate, "from_messages", lambda *a: Prompt())
    monkeypatch.setattr(llm_service, "model_profile", lambda *a: {"thinking": True})
    monkeypatch.setitem(sys.modules, "langchain_ollama", SimpleNamespace(ChatOllama=lambda **kw: captured.update(kw) or object()))
    with pytest.raises(llm_service.OutputTruncated, match="Model output truncated"):
        llm_service.complete_json("Generate code", {"password": "example-private-value", "source": "password: str\n"}, output_tokens=7000)
    assert captured["payload"]["password"] == "[REDACTED]"
    assert captured["payload"]["source"] == "password: str\n"
    assert captured["num_predict"] == 7000
    assert captured["reasoning"] is False


def test_truncated_generation_does_not_repeat_the_same_request(monkeypatch):
    from backend.services import generator_service, llm_service
    from backend.core.config import settings
    monkeypatch.setattr(settings(), "generation_mode", "llm")
    feedbacks = []

    def truncated(*a):
        feedbacks.append(a[-1])
        raise llm_service.OutputTruncated("Model output truncated")

    monkeypatch.setattr(generator_service, "_generate_once", truncated)
    with pytest.raises(llm_service.OutputTruncated):
        generator_service.generate("A requested app", "fastapi-web")
    # One deterministic attempt, then exactly one changed retry (concise feedback,
    # recovery sampling); a repeated truncation is reported, never retried again.
    assert len(feedbacks) == 2 and feedbacks[0] is None and "cut off at the output limit" in feedbacks[1]


def test_corrupt_queued_job_does_not_starve_following_request(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from sqlalchemy.orm import sessionmaker
    from backend.services import job_service
    from backend.models.tables import GenerationJob
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory() as db:
        db.add_all([
            GenerationJob(id="invalid", request_json={}, result_json=None),
            GenerationJob(id="valid", request_json={"project_name": "valid-job", "prompt": "Create a simple hello API"}, result_json=None),
        ])
        db.commit()
    targets, finished = [], []

    def sessions():
        if finished:
            raise SystemExit()
        return factory()

    def generate(body, db, job_id):
        assert body.project_name == "valid-job"
        db.get(GenerationJob, job_id).status = "completed"
        db.commit()
        finished.append(job_id)

    monkeypatch.setattr(job_service, "ROOT", tmp_path)
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(job_service, "SessionLocal", sessions)
    monkeypatch.setattr(job_service, "_started", False)
    monkeypatch.setattr(job_service.threading, "Thread", lambda target, **kw: targets.append(target) or SimpleNamespace(start=lambda: None))
    monkeypatch.setattr("backend.api.generator.generation", generate)
    job_service.start_worker()
    with pytest.raises(SystemExit):
        targets[0]()
    with factory() as db:
        assert db.get(GenerationJob, "invalid").status == "failed"
        assert db.get(GenerationJob, "valid").status == "completed"
    assert job_service._started is False
    engine.dispose()


def test_scan_setup_exception_is_persisted_as_failed():
    from sqlalchemy.orm import sessionmaker
    from backend.models.tables import DeadScan
    from backend.services.deadcode.scans import run_scan
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory() as db:
        db.add(DeadScan(id="bad-scan", source_key="fixture", configuration={}))
        db.commit()
    run_scan("bad-scan", factory)
    with factory() as db:
        assert db.get(DeadScan, "bad-scan").status == "failed"
    engine.dispose()


def test_rollout_defaults_allowed_but_approved_probe_changes_rejected():
    expected = [{"name": "app", "image": "image@sha256:abc", "startupProbe": {"httpGet": {"path": "/health", "port": 8000}, "periodSeconds": 3}}]
    live = copy.deepcopy(expected)
    live[0]["startupProbe"].update(timeoutSeconds=1, successThreshold=1)
    live[0]["startupProbe"]["httpGet"]["scheme"] = "HTTP"
    assert contains_expected(live, expected)
    live[0]["startupProbe"]["httpGet"]["path"] = "/wrong"
    assert not contains_expected(live, expected)


def test_factory_call_is_reachable():
    from backend.services.deadcode.analyzer import analyze_sources
    result = analyze_sources({"sample.py": 'def credential_api():\n    return object()\n\ndef entry():\n    credential_api().method()\n\nentry()\n'}, public_api=False)
    assert not any(f["symbol"]["name"] == "credential_api" for f in result["findings"])


def test_retrieval_prioritizes_terminal_exception():
    from backend.services.rag_service import retrieval_query
    query = retrieval_query("startup info\n" * 500 + "RuntimeError: image pull failed\n")
    assert query.startswith("RuntimeError: image pull failed")
    assert len(query) <= 1600


def test_legacy_migration_preserves_data_and_project_ids(tmp_path):
    from backend.core.migrations import upgrade
    engine = create_engine("sqlite:///" + str(tmp_path / "legacy.sqlite"))
    ddl = str(CreateTable(Project.__table__).compile(engine)).replace("AUTOINCREMENT", "")
    with engine.begin() as connection:
        connection.exec_driver_sql(ddl)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Project(id=7, name="legacy-project"))
        db.commit()
    upgrade(engine)
    upgrade(engine)
    with engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
        assert connection.execute(text("SELECT name FROM projects WHERE id=7")).scalar() == "legacy-project"
    with Session(engine) as db:
        project = db.get(Project, 7)
        assert project.created_at.tzinfo is not None
        db.add(ArtifactCheck(id="check", project_id=7, content_hash="abc", kind="test", result={}))
        db.commit()
        db.delete(project)
        db.commit()
        assert db.get(ArtifactCheck, "check") is None
        new = Project(name="new-project")
        db.add(new)
        db.commit()
        assert new.id > 7
        assert db.get(ProjectGitHubBinding, new.id) is None
    engine.dispose()
