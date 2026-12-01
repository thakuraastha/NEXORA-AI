"""Prove the real scanners reject disposable known-bad fixtures; never waive a scan failure."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile

TRIVY = "aquasec/trivy:0.69.3@sha256:bcc376de8d77cfe086a917230e818dc9f8528e3c852f7b1aff648949b6258d1c"
GITLEAKS = "ghcr.io/gitleaks/gitleaks:v8.30.1@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f"


def main():
    evidence = Path(".ci-evidence").resolve()
    evidence.mkdir(exist_ok=True)
    cache = Path(".trivy-cache").resolve()
    cache.mkdir(exist_ok=True)
    sbom = {"bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
            "components": [{"type": "library", "name": "oauthlib", "version": "4.0.0",
                            "purl": "pkg:pypi/oauthlib@4.0.0"}]}
    (evidence / "vulnerable-control.cdx.json").write_text(json.dumps(sbom))
    result = subprocess.run(["docker", "run", "--rm", "-v", f"{evidence}:/evidence", "-v", f"{cache}:/root/.cache/trivy",
        TRIVY, "sbom", "--format", "json", "--output", "/evidence/vulnerable-control.json", "--exit-code", "1",
        "--severity", os.environ.get("TRIVY_SEVERITY", "HIGH,CRITICAL"), "--ignore-unfixed", "/evidence/vulnerable-control.cdx.json"], timeout=180)
    if result.returncode != 1:
        raise ValueError("Vulnerability negative control did not produce the expected policy exit")
    report = json.loads((evidence / "vulnerable-control.json").read_text())
    findings = [v for r in report.get("Results", []) for v in r.get("Vulnerabilities", [])]
    if not any(v.get("VulnerabilityID") == "CVE-2026-49272" and v.get("FixedVersion") for v in findings):
        raise ValueError("Scanner unavailable or expected fixed HIGH vulnerability not detected; inspect the report")
    with tempfile.TemporaryDirectory() as directory:
        # Pattern-only synthetic credential: never valid at GitHub and never committed.
        Path(directory, "fixture.env").write_text("GITHUB_TOKEN=ghp_" + secrets.token_hex(20) + "\n")
        result = subprocess.run(["docker", "run", "--rm", "-v", f"{directory}:/fixture:ro", "-v", f"{evidence}:/evidence",
            GITLEAKS, "dir", "/fixture", "--redact", "--no-banner", "--report-format", "json",
            "--report-path", "/evidence/secret-control.json"], timeout=60)
        if result.returncode != 1:
            raise ValueError("Secret negative control did not reject the synthetic credential")
        findings = json.loads((evidence / "secret-control.json").read_text())
        if not findings or not any(f.get("RuleID") == "github-pat" for f in findings):
            raise ValueError("Secret scanner did not produce the expected rule evidence")
    print(json.dumps({"security_negative_controls": "passed", "known_vulnerability_rejected": True,
                      "synthetic_secret_rejected": True}))


if __name__ == "__main__":
    main()
