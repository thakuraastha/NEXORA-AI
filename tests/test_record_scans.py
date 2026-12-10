"""Each deploy records its Trivy scans under the exact deployed digest (scripts/ci/record_scans.py)."""
import importlib.util
import io
import json

from backend.core.config import ROOT

spec = importlib.util.spec_from_file_location("record_scans", ROOT / "scripts" / "ci" / "record_scans.py")
record_scans = importlib.util.module_from_spec(spec)
spec.loader.exec_module(record_scans)

DIGEST = "sha256:" + "ab" * 32
REPORT = {"ArtifactName": "asia-south1-docker.pkg.dev/p/nexora/platform:" + "c" * 40, "CreatedAt": "2026-11-30T01:00:00Z",
          "Metadata": {"ImageID": "sha256:" + "11" * 32}, "Trivy": {"Version": "0.69.3"},
          "Results": [{"Vulnerabilities": [{"VulnerabilityID": "CVE-2026-1", "Severity": "HIGH", "PkgName": "openssl"},
                                           {"VulnerabilityID": "CVE-2026-2", "Severity": "LOW", "PkgName": "zlib"}]}]}


def test_summary_uses_the_deployed_digest_not_the_local_image_id():
    body = record_scans.summary_for(f"asia-south1-docker.pkg.dev/p/nexora/platform@{DIGEST}", REPORT)
    assert body["image"] == "asia-south1-docker.pkg.dev/p/nexora/platform" and body["image_digest"] == DIGEST
    assert body["source"] == "cloud-build" and body["counts"]["HIGH"] == 1 and body["counts"]["LOW"] == 1


def test_recorded_summaries_are_accepted_by_the_scans_api(client, tmp_path, monkeypatch):
    path = tmp_path / "cloud-platform-trivy.json"
    path.write_text(json.dumps(REPORT))
    sent = []

    def post(api, token, body):
        sent.append(body)
        response = client.post("/api/security/scans", json=body, headers={"Authorization": "Bearer " + token})
        if response.status_code >= 400:  # urllib raises on these
            raise ValueError(response.text)
        return response.status_code

    monkeypatch.setattr(record_scans, "post", post)
    monkeypatch.setattr("sys.stdin", io.StringIO("test-secret\n"))
    assert record_scans.main(["--api", "http://backend:8000", f"registry/platform@{DIGEST}={path}"]) == 0
    history = client.get("/api/security/scans", headers={"Authorization": "Bearer test-secret"}).json()
    assert [(s["image_digest"], s["counts"]["HIGH"]) for s in history] == [(DIGEST, 1)]


def test_a_missing_token_or_bad_reference_is_refused(tmp_path, monkeypatch):
    import pytest

    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    with pytest.raises(SystemExit):
        record_scans.main(["--api", "http://x", "a@sha256:1=r.json"])
    with pytest.raises(ValueError):
        record_scans.summary_for("registry/platform:latest", REPORT)
