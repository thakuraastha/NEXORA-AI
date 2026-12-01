"""Summarize a Trivy JSON image report into the body that POST /api/security/scans records.

    python scripts/ci/trivy_summary.py .ci-evidence/trivy-amd64.json --source ci

Prints the summary on stdout and posts nothing: no build holds a NEXORA operator credential yet.
"""
import argparse
import json
from pathlib import Path

SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN")
TOP = 20


def summarize(report, source, top=TOP):
    metadata = report.get("Metadata") or {}
    digests = metadata.get("RepoDigests") or []
    # The pushed digest when the image has one; otherwise the image ID, which is also a sha256 digest.
    digest = digests[0].rsplit("@", 1)[-1] if digests else metadata.get("ImageID", "")
    vulnerabilities = [v for result in report.get("Results") or [] for v in result.get("Vulnerabilities") or []]
    counts = dict.fromkeys(SEVERITIES, 0)
    findings = {}
    for vulnerability in vulnerabilities:
        severity = vulnerability.get("Severity") if vulnerability.get("Severity") in SEVERITIES else "UNKNOWN"
        counts[severity] += 1
        key = (vulnerability["VulnerabilityID"], vulnerability.get("PkgName", "")[:200])
        findings.setdefault(key, {"id": key[0], "severity": severity, "package": key[1]})
    ordered = sorted(findings.values(), key=lambda f: (SEVERITIES.index(f["severity"]), f["id"], f["package"]))
    return {
        "image": report.get("ArtifactName", ""),
        "image_digest": digest,
        "source": source,
        "scanner": "trivy " + str((report.get("Trivy") or {}).get("Version", "")).strip(),
        "scanned_at": report.get("CreatedAt"),
        "counts": counts,
        "top_findings": ordered[:top],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("report", type=Path)
    parser.add_argument("--source", required=True, help="where the scan ran, e.g. ci or cloud-build")
    args = parser.parse_args()
    print(json.dumps(summarize(json.loads(args.report.read_text()), args.source), indent=2))


if __name__ == "__main__":
    main()
