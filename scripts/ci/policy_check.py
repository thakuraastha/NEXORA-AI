"""Shift-left admission check: run the cluster's Kyverno policies against the repository manifests.

Fails CI when a manifest NEXORA deploys would be rejected at admission, and proves the policies
still bite: every kubernetes/security/tests/violates-*.yaml fixture must be rejected.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
CLI = "ghcr.io/kyverno/kyverno-cli:v1.19.2@sha256:322ec5044d600930cb3af0e56dc33154a2d1d1fba58f4cadad3f47be7e78b11c"
POLICIES = ROOT / "kubernetes/security/kyverno-policies.yaml"
# Manifests that create workloads in the policed namespaces. PLATFORM_IMAGE is replaced at deploy time
# by the exact pushed digest, so a digest-shaped placeholder stands in for it here.
MANIFESTS = ["kubernetes/platform/platform.yaml", "kubernetes/platform/ollama.yaml", "kubernetes/chaos/lab.yaml", "kubernetes/delivery/canary.yaml",
             "kubernetes/delivery/bluegreen.yaml"]
PLACEHOLDER = "registry.invalid/nexora/platform@sha256:" + "0" * 64


def kyverno(resources):
    with tempfile.TemporaryDirectory() as directory:
        for index, path in enumerate(resources):
            text = Path(path).read_text().replace("PLATFORM_IMAGE", PLACEHOLDER).replace("VALIDATION_IMAGE", PLACEHOLDER)
            Path(directory, f"{index}.yaml").write_text(text)
        binary = os.environ.get("NEXORA_KYVERNO_BIN")
        if binary:
            # Cloud Build fallback (no Docker daemon): the same version's release binary, fetched and
            # sha256-verified by scripts/ci/tools.py, applied to the same policies and resources.
            args, policy, folder = [binary, "apply"], str(POLICIES), directory
        else:
            # Run as the calling user: the temporary directory is private (0700) to that user on Linux.
            args = ["docker", "run", "--rm", "--network=none", "--user", f"{os.getuid()}:{os.getgid()}",
                    "-v", f"{POLICIES}:/policy.yaml:ro", "-v", f"{directory}:/res:ro", CLI, "apply"]
            policy, folder = "/policy.yaml", "/res"
        args.append(policy)
        for index in range(len(resources)):
            args += ["--resource", f"{folder}/{index}.yaml"]
        result = subprocess.run(args, capture_output=True, text=True, timeout=180)
    output = result.stdout + result.stderr
    summary = re.search(r"pass: (\d+), fail: (\d+), warn: (\d+), error: (\d+), skip: (\d+)", output)
    if not summary:
        raise SystemExit("Kyverno CLI produced no result summary:\n" + output[-2000:])
    passed, failed, _, errors, _ = map(int, summary.groups())
    return passed, failed, errors, output


def main():
    report = {}
    passed, failed, errors, output = kyverno([ROOT / m for m in MANIFESTS] + [ROOT / "kubernetes/security/tests/compliant.yaml"])
    report["repository_manifests"] = {"pass": passed, "fail": failed, "error": errors}
    if failed or errors or passed < 5:
        print(output)
        raise SystemExit("Repository manifests would be rejected at admission (or policies failed to load)")
    rejected = {}
    for fixture in sorted((ROOT / "kubernetes/security/tests").glob("violates-*.yaml")):
        passed, failed, errors, output = kyverno([fixture])
        rejected[fixture.stem] = failed == 1 and errors == 0
        if not rejected[fixture.stem]:
            print(output)
    report["negative_controls"] = rejected
    print(json.dumps(report, indent=2))
    if not rejected or not all(rejected.values()):
        raise SystemExit("A policy no longer rejects its known-bad fixture")


if __name__ == "__main__":
    sys.exit(main())
