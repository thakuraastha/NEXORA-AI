"""Regression checks for evidence freshness and Kubernetes-only execution boundaries."""

from contextlib import contextmanager
import json
from backend.main import app
from backend.core.database import get_db
from backend.core.security import content_hash
from backend.models.tables import Project, CodeReview, ArtifactCheck
from backend.services.artifact_validation import job_spec


def test_review_recomputes_stale_evidence_for_current_hash(client):
    pid = client.post("/api/projects", json={"project_name": "fresh-review"}, headers={"Authorization": "Bearer test-secret"}).json()["id"]
    with contextmanager(app.dependency_overrides[get_db])() as db:
        p = db.get(Project, pid)
        p.files = {"app/main.py": 'def greet():\n    """Current source."""\n    return 1\n'}
        db.add(
            CodeReview(
                project_id=pid,
                file_path="app/main.py",
                findings_json={"issues": [{"description": "STALE WRONG FINDING"}]},
            )
        )
        db.commit()
    first = client.get(f"/api/projects/{pid}/review", headers={"Authorization": "Bearer test-secret"}).json()
    assert all(row["content_hash"] == first["project"]["content_hash"] for row in first["reviews"])
    assert "STALE WRONG FINDING" not in json.dumps(first["reviews"])
    with contextmanager(app.dependency_overrides[get_db])() as db:
        p = db.get(Project, pid)
        p.files = {"app/main.py": "def broken("}
        db.commit()
    second = client.get(f"/api/projects/{pid}/review", headers={"Authorization": "Bearer test-secret"}).json()
    assert second["reviews"][0]["report"]["valid"] is False
    assert second["project"]["content_hash"] != first["project"]["content_hash"]


def test_standalone_execution_receipt_cannot_authorize_release(client):
    pid = client.post("/api/projects", json={"project_name": "kube-only"}, headers={"Authorization": "Bearer test-secret"}).json()["id"]
    with contextmanager(app.dependency_overrides[get_db])() as db:
        p = db.get(Project, pid)
        p.files = {"app/main.py": "pass\n"}
        p.approved_hash = content_hash(p.files)
        db.add(
            ArtifactCheck(
                id="old-run",
                project_id=pid,
                content_hash=p.approved_hash,
                kind="runtime",
                result={"status": "passed", "executor": "docker"},
            )
        )
        db.commit()
        version = p.approved_hash
    r = client.post(
        f"/api/projects/{pid}/publish",
        json={"content_hash": version, "branch": "review"},
        headers={"Authorization": "Bearer test-secret"},
    )
    assert r.status_code == 409


def test_validation_pod_excludes_host_and_cluster_credentials():
    spec = job_spec("test", "registry/runner@sha256:" + "a" * 64, [], "b" * 64)["spec"]["template"]["spec"]
    assert spec["automountServiceAccountToken"] is False
    assert not spec.get("hostNetwork") and not spec.get("hostPID")
    assert all("hostPath" not in volume and "secret" not in volume for volume in spec["volumes"])
    for container in spec["containers"] + spec["initContainers"]:
        assert container["securityContext"]["allowPrivilegeEscalation"] is False
        assert container["securityContext"]["capabilities"]["drop"] == ["ALL"]
        assert container["resources"]["limits"]["memory"] == "512Mi"


def test_actual_admission_gate_rejects_compiler_invalid_forms():
    from scripts.run_ablations import admission

    rows = admission()
    assert len(rows) == 12
    assert not any(row["full_admitted"] for row in rows)
    assert all(row["without_ast_admitted"] for row in rows)
