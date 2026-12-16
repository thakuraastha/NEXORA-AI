"""Incident memory: failures are remembered with outcomes and recalled for similar new failures."""
AUTH = {"Authorization": "Bearer test-secret"}

CRASH = """Traceback (most recent call last):
  File "/app/app/main.py", line 3, in <module>
    import requests_toolbelt
ModuleNotFoundError: No module named 'requests_toolbelt'
pod/app-7d9f4c Back-off restarting failed container app (CrashLoopBackOff)"""
SAME_CRASH_OTHER_POD = CRASH.replace("app-7d9f4c", "app-11aa22").replace("line 3", "line 4")
OOM = """State: Terminated
Reason: OOMKilled
Exit Code: 137
Last State: Terminated (OOMKilled), memory limit 128Mi"""


def fake_diagnosis(calls):
    def diagnose(log, past_incidents=()):
        calls.append(list(past_incidents))
        module = "requests_toolbelt" if "requests_toolbelt" in log else None
        summary = f"Missing Python module {module}" if module else "Container killed for exceeding its memory limit"
        return {"summary": summary, "possible_causes": [summary + " (root cause)"], "evidence": [],
                "recommended_checks": ["x"], "corrective_actions": ["x"], "uncertainty": "x", "references": [],
                "similar_incidents": list(past_incidents), "redacted_log": log}
    return diagnose


def test_signature_ignores_pod_names_line_numbers_and_timestamps():
    from backend.services.incident_service import signature

    assert signature(CRASH) == signature(SAME_CRASH_OTHER_POD)
    assert signature(CRASH) != signature(OOM)


def test_new_failure_recalls_similar_past_incident_with_its_verified_outcome(client, monkeypatch):
    from backend.api import diagnostics

    calls = []
    monkeypatch.setattr(diagnostics, "diagnose", fake_diagnosis(calls))
    first = client.post("/api/diagnose", json={"log": CRASH}, headers=AUTH).json()
    assert calls[0] == [] and first["incident_id"]
    # The fix was validated in isolation and deployed. Only the system records that outcome (as the
    # self-healing path does after a verified redeploy); the API refuses to accept it from a caller.
    forged = client.patch(f"/api/incidents/{first['incident_id']}", headers=AUTH,
                          json={"validation_status": "passed", "deployment_status": "deployed"})
    assert forged.status_code == 422
    from contextlib import contextmanager

    from backend.core.database import get_db
    from backend.main import app
    from backend.models.tables import Incident
    from backend.services import incident_service

    with contextmanager(app.dependency_overrides[get_db])() as db:
        row = db.get(Incident, first["incident_id"])
        incident_service.update(db, row, validation_status="passed", deployment_status="deployed",
                                resolution="removed the unused import")
        db.commit()
        assert incident_service.summary(row)["outcome"] == "resolved: validated fix deployed"
    client.post("/api/diagnose", json={"log": OOM}, headers=AUTH)
    # A similar crash later: the model is given the resolved incident, the unrelated OOM is not recalled.
    second = client.post("/api/diagnose", json={"log": SAME_CRASH_OTHER_POD}, headers=AUTH).json()
    recalled = calls[-1]
    assert [i["incident_id"] for i in recalled] == [first["incident_id"]]
    assert recalled[0]["outcome"] == "resolved: validated fix deployed" and recalled[0]["relevance"] >= 0.55
    assert second["similar_incidents"][0]["resolution"] == "removed the unused import"
    # Same signature: counted as a recurrence of the remembered incident, not a new one.
    assert second["incident_id"] == first["incident_id"]
    assert client.get(f"/api/incidents/{first['incident_id']}", headers=AUTH).json()["occurrences"] == 2


def test_fix_proposal_is_attached_to_the_incident(client, monkeypatch):
    from backend.api import diagnostics

    monkeypatch.setattr(diagnostics, "diagnose", fake_diagnosis([]))
    monkeypatch.setattr(diagnostics, "suggest", lambda log, path, before, result: {
        "after": "", "explanation": "Remove the unused requests_toolbelt import", "verification": ["x"],
        "diff": "-import requests_toolbelt", "content_hash": "h", "file_path": path})
    body = {"log": CRASH, "file_path": "app/main.py", "before": "import requests_toolbelt\n"}
    response = client.post("/api/fixes/suggest", json=body, headers=AUTH).json()
    detail = client.get(f"/api/incidents/{response['incident_id']}", headers=AUTH).json()
    assert detail["fix"] == "Remove the unused requests_toolbelt import"
    assert detail["fix_json"]["diff"] == "-import requests_toolbelt"
    search = client.get("/api/incidents", params={"q": SAME_CRASH_OTHER_POD}, headers=AUTH).json()
    assert search and search[0]["incident_id"] == response["incident_id"]


def test_incidents_require_authentication_and_valid_outcomes(client, monkeypatch):
    from backend.api import diagnostics

    monkeypatch.setattr(diagnostics, "diagnose", fake_diagnosis([]))
    created = client.post("/api/diagnose", json={"log": OOM}, headers=AUTH).json()
    assert client.get("/api/incidents").status_code == 401
    assert client.get(f"/api/incidents/{created['incident_id']}").status_code == 401
    bad = client.patch(f"/api/incidents/{created['incident_id']}", headers=AUTH, json={"deployment_status": "fixed"})
    assert bad.status_code == 422


def test_existing_database_is_migrated_to_incident_memory(tmp_path):
    import sqlite3

    from sqlalchemy import create_engine, inspect

    from backend.core.migrations import HEAD, upgrade

    engine = create_engine("sqlite:///" + str(tmp_path / "nexora.db"))
    upgrade(engine)
    assert "incidents" in inspect(engine).get_table_names()
    with sqlite3.connect(tmp_path / "nexora.db") as connection:
        assert connection.execute("select version_num from alembic_version").fetchone()[0] == HEAD
    engine.dispose()
