"""SBOM generation in CI and Cloud Build, and the bounded CVE history API (spec 7, DevSecOps)."""
import json
import re
from datetime import datetime, timedelta, timezone

import pytest
import yaml

from backend.core.config import ROOT, settings
from tests.test_frontend import ui  # noqa: F401 (pytest fixture)

AUTH = {"Authorization": "Bearer test-secret"}
TRIVY = re.compile(r"aquasec/trivy[^\s\"']*")
DIGEST = "sha256:" + "a" * 64


def scan(**overrides):
    body = {
        "image": "ghcr.io/nexora/app:abc-amd64",
        "image_digest": DIGEST,
        "source": "ci",
        "scanner": "trivy 0.69.3",
        "scanned_at": "2026-11-30T10:00:00Z",
        "counts": {"CRITICAL": 1, "HIGH": 2, "MEDIUM": 0, "LOW": 0, "UNKNOWN": 0},
        "top_findings": [{"id": "CVE-2026-0001", "severity": "CRITICAL", "package": "openssl"},
                         {"id": "GHSA-abcd-efgh-ijkl", "severity": "HIGH", "package": "requests"}],
    }
    body.update(overrides)
    return body


def test_ci_and_cloud_build_generate_cyclonedx_sbom_with_the_pinned_trivy():
    ci_text = (ROOT / ".github/workflows/ci.yml").read_text()
    cloud_text = (ROOT / "deploy/gcp/cloudbuild.yaml").read_text()
    # One Trivy, pinned by version and digest, everywhere it runs.
    (pinned,) = set(TRIVY.findall(ci_text + cloud_text))
    assert re.fullmatch(r"aquasec/trivy:\d+\.\d+\.\d+@sha256:[a-f0-9]{64}", pinned)
    jobs = yaml.safe_load(ci_text)["jobs"]
    for job, report in [("verify", '"/evidence/trivy-$arch.json"'), ("platform-security", "/evidence/platform-trivy.json")]:
        steps = jobs[job]["steps"]
        assert ".sbom" in steps[1]["run"]  # Initialize evidence creates the SBOM directory
        index, step = next((i, s) for i, s in enumerate(steps) if "convert --format cyclonedx" in s.get("run", ""))
        assert pinned + " convert --format cyclonedx --output" in step["run"] and report in step["run"]
        # Generated from the scan's own report even when the CVE gate failed, then uploaded as its own artifact.
        assert step["if"] == "success() || failure()"
        assert any("image --format json" in s.get("run", "") for s in steps[:index])
        upload = steps[index + 1]
        assert upload["uses"].startswith("actions/upload-artifact@") and upload["if"] == "success() || failure()"
        assert upload["with"]["path"] == ".sbom/" and upload["with"]["name"].startswith("sbom-")
    steps = {s["id"]: s for s in yaml.safe_load(cloud_text)["steps"]}
    script = steps["scan-built-images"]["args"][-1]
    assert script.index("image --format json") < script.index("convert --format cyclonedx") < script.index('test "$$code" = 0')
    assert "--output /evidence/cloud-$$name-sbom.cdx.json /evidence/cloud-$$name-trivy.json" in script
    assert "cat /workspace/.ci-evidence/cloud-$$name-sbom.cdx.json" in script
    # No bucket, no new paid service, and no posting credential in the build: the reports travel with the
    # release and the VM, which already holds the operator credential, records them after the release verified.
    assert "gs://" not in cloud_text and "artifacts" not in yaml.safe_load(cloud_text)
    assert "curl" not in script and "ADMIN_TOKEN" not in cloud_text
    deploy_step = next(s for s in yaml.safe_load(cloud_text)["steps"] if s["id"] == "deploy")["args"][-1]
    assert "cloud-*-trivy.json" in deploy_step
    vm = (ROOT / "deploy" / "gcp" / "deploy_on_vm.sh").read_text()
    assert "scripts/ci/record_scans.py" in vm and "| base64 -d |" in vm, "the token reaches the recorder on stdin"


def test_dependency_lock_files_are_scanned_at_the_image_rule_with_the_reviewed_exceptions():
    ci_text = (ROOT / ".github/workflows/ci.yml").read_text()
    cloud_text = (ROOT / "deploy/gcp/cloudbuild.yaml").read_text()
    (pinned,) = set(TRIVY.findall(ci_text + cloud_text))
    steps = yaml.safe_load(ci_text)["jobs"]["verify"]["steps"]
    index, step = next((i, s) for i, s in enumerate(steps) if " fs " in s.get("run", ""))
    run = step["run"]
    # Same pinned Trivy and the same fail rule as the image scan: policy-file severities, fixed findings, exit 1.
    for flag in (pinned + " fs ", "--scanners vuln", '--severity "$TRIVY_SEVERITY"', "--ignore-unfixed", "--exit-code 1",
                 "--format json --output /evidence/trivy-dependencies.json", "--ignorefile /repo/.trivyignore.yaml"):
        assert flag in run, flag
    assert index < next(i for i, s in enumerate(steps) if "image --format json" in s.get("run", ""))
    script = {s["id"]: s for s in yaml.safe_load(cloud_text)["steps"]}["scan-built-images"]["args"][-1]
    for flag in (pinned, " fs ", "--scanners vuln", "--severity $$TRIVY_SEVERITY", "--ignore-unfixed", "--exit-code 1",
                 "--output /evidence/cloud-dependencies-trivy.json", "--ignorefile /repo/.trivyignore.yaml"):
        assert flag in script, flag
    assert script.index("cloud-dependencies-trivy.json") < script.index('test "$$deps" = 0') < script.index("image --format")
    # The file pattern covers every committed pip requirements and lock file, in both pipelines.
    (pattern,) = set(re.findall(r"--file-patterns '(pip:[^']+)'", ci_text + cloud_text))
    regex = re.compile(pattern.removeprefix("pip:"))
    skipped = {".git", ".venv", "data", "generated_projects", "node_modules"}
    manifests = [path.relative_to(ROOT).as_posix() for path in ROOT.rglob("*")
                 if path.is_file() and not skipped & set(path.relative_to(ROOT).parts)
                 and re.fullmatch(r"(requirements[^/]*\.txt|[^/]*\.lock)", path.name)
                 and not path.name.endswith(".worker.lock") and path.name != "delivery-approval.lock"]
    assert {"requirements.lock", "requirements-ci.lock", "frontend/requirements.lock"} <= set(manifests)
    assert all(regex.search(name) for name in manifests), [n for n in manifests if not regex.search(n)]


def test_scan_summary_is_authenticated_validated_and_size_bounded(client, monkeypatch):
    assert client.post("/api/security/scans", json=scan()).status_code == 401
    assert client.get("/api/security/scans").status_code == 401
    monkeypatch.setattr(settings(), "access_users_json", json.dumps({"dev": {"token": "dev-token", "role": "developer"}}))
    developer = {"Authorization": "Bearer dev-token"}
    assert client.post("/api/security/scans", json=scan(), headers=developer).status_code == 403
    assert client.get("/api/security/scans", headers=developer).status_code == 200
    future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    for bad in [
        scan(image_digest="sha256:short"),
        scan(image_digest="latest"),
        scan(scanned_at="2026-11-30T10:00:00"),  # no timezone
        scan(scanned_at=future),
        scan(counts={"CRITICAL": -1}),
        scan(counts={"CRITICAL": 1, "SEVERE": 3}),
        scan(top_findings=[{"id": "CVE-2026-0001", "severity": "CRITICAL", "package": "x", "fix": "y"}]),
        scan(top_findings=[{"id": "<script>", "severity": "HIGH"}]),
        scan(top_findings=[{"id": f"CVE-2026-{n:04d}", "severity": "HIGH"} for n in range(21)], counts={"HIGH": 21}),
        scan(counts={"CRITICAL": 0, "HIGH": 2}),  # a CRITICAL top finding the counts do not report
        scan(source="CI pipeline"),
        scan(extra="field"),
    ]:
        assert client.post("/api/security/scans", json=bad, headers=AUTH).status_code == 422, bad
    padded = json.dumps(scan()) + " " * 70_000
    oversized = client.post("/api/security/scans", content=padded, headers={**AUTH, "Content-Type": "application/json"})
    assert oversized.status_code == 413
    assert client.get("/api/security/scans", headers=AUTH).json() == []
    created = client.post("/api/security/scans", json=scan(), headers=AUTH)
    assert created.status_code == 201
    stored = created.json()
    assert stored["total"] == 3 and stored["recorded_by"] == "local-admin"
    assert [f["id"] for f in stored["top_findings"]] == ["CVE-2026-0001", "GHSA-abcd-efgh-ijkl"]
    # A retried post of the same digest and scan time is not stored twice.
    again = client.post("/api/security/scans", json=scan(scanned_at="2026-11-30T15:30:00+05:30"), headers=AUTH)
    assert again.status_code == 200 and again.json()["id"] == stored["id"]
    assert len(client.get("/api/security/scans", headers=AUTH).json()) == 1


def test_history_is_newest_first_and_filterable_by_digest(client):
    other = "sha256:" + "b" * 64
    for when, digest in [("2026-11-28T10:00:00Z", DIGEST), ("2026-11-30T10:00:00Z", other),
                         ("2026-11-29T10:00:00Z", DIGEST), ("2026-11-30T10:00:00Z", DIGEST)]:
        assert client.post("/api/security/scans", json=scan(scanned_at=when, image_digest=digest), headers=AUTH).status_code == 201
    rows = client.get("/api/security/scans", headers=AUTH).json()
    # Scan time first; equal scan times by recording order (the later recording first).
    assert [(r["scanned_at"][:10], r["image_digest"][7]) for r in rows] == [
        ("2026-11-30", "a"), ("2026-11-30", "b"), ("2026-11-29", "a"), ("2026-11-28", "a")]
    assert all(r["scanned_at"].endswith("+00:00") for r in rows)
    only = client.get("/api/security/scans", params={"image_digest": other}, headers=AUTH).json()
    assert [r["image_digest"] for r in only] == [other]
    assert len(client.get("/api/security/scans", params={"limit": 2}, headers=AUTH).json()) == 2
    assert client.get("/api/security/scans", params={"limit": 201}, headers=AUTH).status_code == 422
    assert client.get("/api/security/scans", params={"image_digest": "latest"}, headers=AUTH).status_code == 422


def test_retention_keeps_only_the_most_recently_recorded_scans(client, monkeypatch):
    from backend.services import scan_history

    monkeypatch.setattr(scan_history, "RETENTION", 3)
    start = datetime(2026, 11, 1, tzinfo=timezone.utc)
    for day in range(5):
        when = (start + timedelta(days=day)).isoformat()
        assert client.post("/api/security/scans", json=scan(scanned_at=when), headers=AUTH).status_code == 201
    rows = client.get("/api/security/scans", headers=AUTH).json()
    assert [r["scanned_at"][:10] for r in rows] == ["2026-11-05", "2026-11-04", "2026-11-03"]


def test_trivy_report_summary_is_accepted_by_the_history_api(client):
    from scripts.ci.trivy_summary import summarize

    def vuln(cve, severity, package):
        return {"VulnerabilityID": cve, "Severity": severity, "PkgName": package}

    report = {
        "Trivy": {"Version": "0.69.3"},
        "CreatedAt": "2026-11-30T10:00:00.123456789Z",
        "ArtifactName": "nexora-platform-check",
        "Metadata": {"ImageID": "sha256:" + "c" * 64, "RepoDigests": []},
        "Results": [
            {"Target": "debian", "Vulnerabilities": [vuln("CVE-2026-0003", "HIGH", "zlib"), vuln("CVE-2026-0002", "CRITICAL", "openssl")]},
            {"Target": "Python", "Vulnerabilities": [vuln("CVE-2026-0003", "HIGH", "zlib"), vuln("CVE-2026-0009", "NEGLIGIBLE", "pip")]},
            {"Target": "Node", "Packages": [{"Name": "left-pad"}]},
        ],
    }
    body = summarize(report, "ci")
    assert body["image_digest"] == "sha256:" + "c" * 64 and body["scanner"] == "trivy 0.69.3"
    assert body["counts"] == {"CRITICAL": 1, "HIGH": 2, "MEDIUM": 0, "LOW": 0, "UNKNOWN": 1}
    assert [f["id"] for f in body["top_findings"]] == ["CVE-2026-0002", "CVE-2026-0003", "CVE-2026-0009"]
    assert client.post("/api/security/scans", json=body, headers=AUTH).status_code == 201
    pushed = {**report, "Metadata": {"ImageID": "sha256:" + "c" * 64, "RepoDigests": ["ghcr.io/x/y@sha256:" + "d" * 64]}}
    assert summarize(pushed, "cloud-build")["image_digest"] == "sha256:" + "d" * 64
    many = {**report, "Results": [{"Vulnerabilities": [vuln(f"CVE-2026-{n:04d}", "LOW", "p") for n in range(40)]}]}
    assert len(summarize(many, "ci")["top_findings"]) == 20


def test_existing_database_is_migrated_to_scan_history(tmp_path):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect, text
    from sqlalchemy.orm import Session

    from backend.core.migrations import HEAD, upgrade
    from backend.models.tables import VulnerabilityScan
    from backend.services import scan_history

    engine = create_engine("sqlite:///" + str(tmp_path / "nexora.db"))
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    with engine.connect() as connection:
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "0005_incident_record")
    # A database from the previous release: no scan history table, existing workspace data.
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE vulnerability_scans"))
        connection.execute(text("INSERT INTO projects (id, name, description, prompt, template, repository_url, files, approved_hash, created_at) "
                                "VALUES (3, 'kept', '', '', 'fastapi-hello', '', '{}', '', CURRENT_TIMESTAMP)"))
    assert "vulnerability_scans" not in inspect(engine).get_table_names()
    upgrade(engine)
    upgrade(engine)  # already at head: a no-op
    inspector = inspect(engine)
    assert {"ix_vulnerability_scans_image_digest", "ix_vulnerability_scans_scanned_at"} <= {i["name"] for i in inspector.get_indexes("vulnerability_scans")}
    assert {c.name for c in VulnerabilityScan.__table__.columns} == {c["name"] for c in inspector.get_columns("vulnerability_scans")}
    with engine.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD == "0011_platform_release_history"
        assert connection.execute(text("SELECT name FROM projects WHERE id = 3")).scalar() == "kept"
    with Session(engine) as db:
        when = datetime(2026, 11, 30, 10, tzinfo=timezone.utc)
        body = {"image": "x", "image_digest": DIGEST, "source": "ci", "scanned_at": when, "counts": {"HIGH": 1}, "top_findings": []}
        row, created = scan_history.record(db, body, "local-admin")
        db.commit()
        assert created and not scan_history.record(db, body, "local-admin")[1]
        assert scan_history.history(db)[0]["scanned_at"] == when.isoformat()
        with pytest.raises(Exception):
            db.add(VulnerabilityScan(image="x", image_digest=DIGEST, source="ci", scanned_at=when))
            db.commit()
    engine.dispose()


def test_security_page_shows_the_recorded_cve_trend(ui):  # noqa: F811 (pytest fixture)
    from streamlit.testing.v1 import AppTest

    from tests.test_frontend import FRONTEND, clean, field

    for when, critical in [("2026-11-28T10:00:00Z", 3), ("2026-11-30T10:00:00Z", 1)]:
        body = scan(scanned_at=when, counts={"CRITICAL": critical, "HIGH": 2})
        assert ui.client.post("/api/security/scans", json=body, headers=AUTH).status_code == 201
    view = AppTest.from_file(str(FRONTEND / "app.py"), default_timeout=30).run()
    field(view, "Workspace token").input("test-secret").run()
    view.switch_page("views/21_Vulnerabilities.py").run()
    clean(view)
    assert "CVE history" in [s.value for s in view.subheader]
    table = view.dataframe[-1].value
    assert list(table["CRITICAL"]) == [1, 3] and list(table["image_digest"]) == [DIGEST, DIGEST]
    assert list(table["top_findings"])[0] == "CVE-2026-0001, GHSA-abcd-efgh-ijkl"


def test_security_pages_have_distinct_jobs(ui):  # noqa: F811 (pytest fixture)
    """Security scans and Vulnerabilities used to render the same page; each now owns one subject."""
    from streamlit.testing.v1 import AppTest

    from tests.test_frontend import FRONTEND

    view = AppTest.from_file(str(FRONTEND / "app.py"), default_timeout=30).run()
    view.switch_page("views/20_Security.py").run()
    headers = [h.value for h in view.subheader]
    assert "CI security evidence" in headers and "CVE history" not in headers
    view.switch_page("views/21_Vulnerabilities.py").run()
    headers = [h.value for h in view.subheader]
    assert "CI security evidence" not in headers
    # With no recorded summaries the CVE trend is hidden; the page says where the scan evidence lives.
    assert "CVE history" not in headers
    assert any("Sign in to read recorded vulnerability scan summaries" in c.value for c in view.caption)


def test_recorded_research_results_ship_in_the_platform_image():
    """2 Dec: the Benchmarks results file was excluded by .dockerignore (docs/*), so the live endpoint answered
    not_recorded. The image must carry it, and the endpoint must serve it."""
    import json
    from fnmatch import fnmatch

    ignore = [line.strip() for line in (ROOT / ".dockerignore").read_text().splitlines() if line.strip() and not line.startswith("#")]
    path = "docs/research/results.json"
    excluded = False
    for rule in ignore:  # Docker semantics: the last matching rule wins; "!" re-includes.
        negate, pattern = rule.startswith("!"), rule.lstrip("!")
        if fnmatch(path, pattern) or fnmatch(path, pattern.rstrip("/") + "/*") or path.startswith(pattern.rstrip("/") + "/"):
            excluded = not negate
    assert not excluded, ".dockerignore drops docs/research/results.json from the image"
    data = json.loads((ROOT / path).read_text())
    assert data["reports"] and {r["baseline"] for r in data["reports"]} >= {"B", "C", "D", "E"}
