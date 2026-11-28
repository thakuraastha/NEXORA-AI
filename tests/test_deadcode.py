"""Static-analysis fixtures and shared-database workflow regressions. Scanned code never runs."""

import ast
from contextlib import contextmanager
import pytest
from sqlalchemy.orm import sessionmaker
from backend.core.database import get_db
from backend.main import app
from backend.models.tables import DeadScan, DeadFinding
from backend.services.deadcode.analyzer import analyze_sources
from backend.services.deadcode.scans import run_scan
from backend.services.deadcode.patches import propose

AUTH = {"Authorization": "Bearer test-secret"}


def candidates(files, **options):
    result = analyze_sources(files, public_api=options.pop("public_api", False), **options)
    return {item["symbol"]["qualified_name"]: item for item in result["findings"]}, result


def test_unused_called_callback_and_framework_roots():
    findings, graph = candidates(
        {
            "app.py": """def _unused():
    return 0
def _called():
    return 1
def _callback():
    return 2
@router.get('/run')
def handler():
    return _called()
@app.middleware("http")
async def metrics(request, call_next):
    return await call_next(request)
@app.exception_handler(ValueError)
def errors(request, exc):
    return {"error": str(exc)}
register(_callback)
"""
        }
    )
    assert set(findings) == {"app._unused"}
    assert any(e["type"] == "REGISTERS_CALLBACK" and e["target"].endswith("::_callback") for e in graph["edges"])


def test_unreachable_recursive_group_has_callers_but_is_still_candidate():
    findings, _ = candidates({"a.py": "def _a():\n    return _b()\ndef _b():\n    return _a()\n"})
    assert len(findings) == 2
    assert all(f["callers"] and f["category"] == "unreachable_group" for f in findings.values())


def test_qualified_cross_file_resolution_never_picks_first_duplicate():
    findings, graph = candidates(
        {
            "a.py": "def work():\n    return 1\n",
            "b.py": "def work():\n    return 2\n",
            "entry.py": "from a import work\nwork()\n",
        }
    )
    assert "a.work" not in findings and "b.work" in findings
    calls = [e for e in graph["edges"] if e["type"] == "CALLS"]
    assert [e["target"] for e in calls] == ["a.py::work"]


def test_method_resolution_is_scoped_and_unknown_receiver_is_uncertain():
    findings, graph = candidates(
        {
            "classes.py": """class A:
    def same(self): return 1
    def run(self): return self.same()
class B:
    def same(self): return 2
object_unknown.same()
"""
        }
    )
    calls = [e for e in graph["edges"] if e["type"] == "CALLS" and e["source"] == "classes.py::A.run"]
    assert [e["target"] for e in calls] == ["classes.py::A.same"]
    assert findings["classes.B.same"]["confidence"] == "low"


def test_public_api_and_explicit_entry_points_are_protected():
    files = {"lib.py": "def public():\n    return 1\ndef _entry():\n    return 2\n"}
    findings, _ = candidates(files, public_api=True, entry_points=["lib._entry"])
    assert not findings


def test_parameter_shadowing_does_not_resolve_to_unrelated_global():
    _, graph = candidates({"a.py": "def handler(): return 1\ndef run(handler): handler()\n"})
    assert not any(
        e["type"] == "CALLS" and e["source"] == "a.py::run" and e["target"] == "a.py::handler" for e in graph["edges"]
    )


def test_parse_failure_degrades_scope_and_never_creates_symbols_for_failed_file():
    findings, graph = candidates({"a.py": "def _unused():return 1\n", "broken.py": "def nope("})
    assert graph["failed_files"]
    assert not any(node["file"] == "broken.py" for node in graph["nodes"])
    assert all(f["confidence"] == "low" for f in findings.values())


def test_import_containment_does_not_imply_execution():
    findings, _ = candidates({"lib.py": "def _unused(): return 1\n", "entry.py": "import lib\n"})
    assert "lib._unused" in findings


def test_tests_and_lifecycle_hooks_are_roots_when_enabled():
    findings, _ = candidates(
        {"test_app.py": "def _helper():return 1\ndef test_works():_helper()\n"}, include_tests=True
    )
    assert not findings


def test_reflection_is_reported_without_executing_source():
    findings, graph = candidates({"a.py": 'def _unused(): return 1\ngetattr(runtime, "_unused")()\n'})
    assert findings["a._unused"]["confidence"] == "low"
    assert graph["unresolved"] and graph["limitations"]


def test_parse_cache_reuses_files_but_graph_rebuilds_changed_dependencies():
    files = {"a.py": "def _helper():return 1\n", "b.py": "from a import _helper\n_helper()\n"}
    _, before = candidates(files)
    files["b.py"] = "from a import _helper\n"
    findings, after = candidates(files)
    assert "a._helper" in findings
    assert after["timing"]["parse_cache_hits"] >= 1


def test_safe_removal_keeps_decorators_and_empty_class_syntax_correct():
    source = "class C:\n    @staticmethod\n    def _unused():\n        return 1\n"
    findings, _ = candidates({"a.py": source})
    modified, diff, _ = propose({"a.py": source}, list(findings.values()))
    ast.parse(modified["a.py"])
    assert "@staticmethod" not in modified["a.py"] and "pass" in modified["a.py"]
    assert "--- a/a.py" in diff and "+++ b/a.py" in diff


def test_nested_removal_bundle_rejects_overlapping_edits():
    findings, _ = candidates({"a.py": "def _outer():\n    def _inner():\n        return 1\n    return 2\n"})
    with pytest.raises(ValueError, match="Overlapping"):
        propose({"a.py": "def _outer():\n    def _inner():\n        return 1\n    return 2\n"}, list(findings.values()))


@pytest.fixture
def scan_client(client, monkeypatch):
    # Run queued work explicitly against the fixture database, never the real workspace DB.
    monkeypatch.setattr("backend.api.deadcode.schedule", lambda *args: None)
    return client


def complete(client, files, **options):
    response = client.post(
        "/api/dead-code/scans",
        headers=AUTH,
        json={"mode": "upload", "label": "fixture", "files": files, "public_api": False, **options},
    )
    assert response.status_code == 202, response.text
    scan_id = response.json()["scan_id"]
    with contextmanager(app.dependency_overrides[get_db])() as db:
        factory = sessionmaker(bind=db.get_bind(), expire_on_commit=False)
    run_scan(scan_id, factory)
    return scan_id, client.get(f"/api/dead-code/scans/{scan_id}/findings", headers=AUTH).json()


def test_scan_review_suppression_history_and_matching(scan_client):
    client = scan_client
    first, findings = complete(client, {"a.py": "def _unused():return 1\n"})
    identifier = findings[0]["id"]
    response = client.post(
        f"/api/dead-code/findings/{identifier}/review",
        headers=AUTH,
        json={"status": "suppressed", "reason": "Used by external plugin system"},
    )
    assert response.status_code == 200
    second, again = complete(client, {"a.py": "\n\ndef _unused():return 1\n"})
    assert again[0]["id"] == identifier and again[0]["review_status"] == "suppressed"
    assert again[0]["first_seen"] == findings[0]["first_seen"]
    events = client.get(f"/api/dead-code/findings/{identifier}/history", headers=AUTH).json()
    assert events[0]["actor"] == "local-admin" and events[0]["reason"] == "Used by external plugin system"
    comparison = client.get("/api/dead-code/compare", params={"before": first, "after": second}, headers=AUTH).json()
    assert comparison["persisting"] == [identifier]


def test_failed_scan_cannot_resolve_prior_candidate(scan_client):
    client = scan_client
    first, items = complete(client, {"a.py": "def _unused():return 1\n"})
    identifier = items[0]["id"]
    after, _ = complete(client, {"a.py": "def incomplete("})
    assert client.get(f"/api/dead-code/scans/{after}", headers=AUTH).json()["status"] == "partial"
    with contextmanager(app.dependency_overrides[get_db])() as db:
        assert db.get(DeadFinding, identifier).status == "open"


def test_complete_removal_verified_but_manual_resolution_never_changes_source(scan_client):
    client = scan_client
    first, items = complete(client, {"a.py": "def _unused():return 1\n"})
    identifier = items[0]["id"]
    after, _ = complete(client, {"a.py": "value=1\n"})
    with contextmanager(app.dependency_overrides[get_db])() as db:
        record = db.get(DeadFinding, identifier)
        assert record.status == "resolved" and record.resolution == "verified_by_scan:" + after
        assert db.get(DeadScan, first).sources["a.py"].startswith("def _unused")


def test_renamed_symbol_is_not_silently_verified_removed(scan_client):
    client = scan_client
    _, items = complete(client, {"a.py": "def _old():return 1\n"})
    complete(client, {"a.py": "def _new():return 1\n"})
    with contextmanager(app.dependency_overrides[get_db])() as db:
        assert db.get(DeadFinding, items[0]["id"]).status == "open"


def test_patch_workflow_requires_confirmation_records_unavailable_checks_and_stale_source(scan_client):
    client = scan_client
    scan_id, items = complete(client, {"a.py": "def _unused():\n    return 1\n"})
    identifier = items[0]["id"]
    path = f"/api/dead-code/scans/{scan_id}/patches"
    assert client.post(path, headers=AUTH, json={"finding_ids": [identifier]}).status_code == 409
    client.post(
        f"/api/dead-code/findings/{identifier}/review",
        headers=AUTH,
        json={"status": "confirmed_unused", "reason": "Reviewed scope and callers carefully"},
    )
    patch = client.post(path, headers=AUTH, json={"finding_ids": [identifier]}).json()
    validated = client.post(f"/api/dead-code/patches/{patch['id']}/validate", headers=AUTH).json()
    assert validated["validation"]["tested"] is False
    assert any(
        c["check"] == "targeted_tests" and c["status"] == "unavailable" for c in validated["validation"]["checks"]
    )
    complete(client, {"a.py": "def _unused():\n    return 2\n"})
    stale = client.post(f"/api/dead-code/patches/{patch['id']}/validate", headers=AUTH).json()
    assert stale["validation"]["state"] == "stale_or_inapplicable"


def test_deadcode_requires_authentication_and_forbids_path_escape(scan_client):
    client = scan_client
    assert client.get("/api/dead-code/scans").status_code == 401
    assert client.post("/api/dead-code/scans", json={"mode": "workspace"}).status_code == 401
    assert (
        client.post("/api/dead-code/scans", headers=AUTH, json={"mode": "workspace", "directory": "../"}).status_code
        == 422
    )
    assert (
        client.post(
            "/api/dead-code/scans", headers=AUTH, json={"mode": "upload", "files": {"../outside.py": "pass"}}
        ).status_code
        == 422
    )


def test_named_viewer_reads_but_cannot_start_scan(scan_client, monkeypatch):
    import json
    from backend.core.config import settings

    monkeypatch.setattr(
        settings(), "access_users_json", json.dumps({"viewer": {"token": "viewer-secret", "role": "viewer"}})
    )
    headers = {"Authorization": "Bearer viewer-secret"}
    assert scan_client.get("/api/dead-code/scans", headers=headers).status_code == 200
    assert scan_client.post("/api/dead-code/scans", headers=headers, json={"mode": "workspace"}).status_code == 403


def test_detection_fixture_precision_and_recall():
    findings, _ = candidates(
        {
            "fixture.py": """def _unused(): return 0
def _cycle_a(): return _cycle_b()
def _cycle_b(): return _cycle_a()
def _used(): return 1
def _callback(): return 2
@router.get('/start')
def start(): return _used()
register(_callback)
"""
        }
    )
    expected = {"fixture._unused", "fixture._cycle_a", "fixture._cycle_b"}
    predicted = set(findings)
    assert (
        predicted == expected
    )  # This bounded fixture has zero false positives/negatives; not a general accuracy claim.


def test_explicit_exports_and_dependency_annotations_are_roots_or_references():
    findings, _ = candidates(
        {
            "api.py": """def _exported(): return 1
__all__ = ["_exported"]
def _provider(): return 2
@router.get('/work')
def route(value: Depends(_provider)):
    return value
"""
        }
    )
    assert "api._exported" not in findings
    assert "api._provider" not in findings


def test_patch_without_trailing_newline_applies_exactly():
    from backend.services.deadcode.patches import validate

    source = "def _unused(): return 1"
    findings, _ = candidates({"a.py": source})
    modified, diff, _ = propose({"a.py": source}, list(findings.values()))
    assert "\\ No newline at end of file" in diff
    result = validate({"a.py": source}, modified)
    assert next(check for check in result["checks"] if check["check"] == "combined_patch_result")["status"] == "passed"


def test_feature_migration_is_repeatable_and_preserves_projects(tmp_path):
    from sqlalchemy import create_engine, text
    from scripts.migrate_dead_code import upgrade

    engine = create_engine("sqlite:///" + str(tmp_path / "migration.sqlite"))
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT)"))
        connection.execute(text("INSERT INTO projects (id,name) VALUES (1,'preserved')"))
    upgrade(engine)
    upgrade(engine)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT name FROM projects WHERE id=1")).scalar() == "preserved"
        assert connection.execute(text("SELECT COUNT(*) FROM feature_migrations")).scalar() == 1
    engine.dispose()


def test_unicode_separator_inside_string_does_not_shift_removal_ranges():
    source = 'caption = "first\u2028second"\n\ndef _unused():\n    return 1\n\nvalue = 2\n'
    findings, _ = candidates({"a.py": source})
    modified, _, _ = propose({"a.py": source}, list(findings.values()))
    assert 'caption = "first\u2028second"' in modified["a.py"]
    assert "value = 2" in modified["a.py"]
    assert "def _unused" not in modified["a.py"]


@pytest.mark.parametrize(
    "source, expected",
    [
        (
            '"""Doc."""\n\n\ndef greet():\n    return 1\n\n\ndef _old():\n    return 2\n',
            '"""Doc."""\n\n\ndef greet():\n    return 1\n',
        ),
        (
            "def a():\n    return 1\n\n\ndef _old():\n    return 2\n\n\ndef c():\n    return 3\n",
            "def a():\n    return 1\n\n\ndef c():\n    return 3\n",
        ),
        ("def _old():\n    return 2\n\n\ndef keep():\n    return 1\n", "def keep():\n    return 1\n"),
    ],
)
def test_removal_deletes_cleanly_without_stray_pass(source, expected):
    from backend.services.deadcode.patches import validate

    findings, _ = candidates({"a.py": source}, public_api=True)
    modified, _, _ = propose({"a.py": source}, [findings["a._old"]])
    assert modified["a.py"] == expected
    checks = {check["check"]: check["status"] for check in validate({"a.py": source}, modified)["checks"]}
    assert checks["ruff"] in {"passed", "unavailable"} and checks["format"] in {"passed", "unavailable"}
