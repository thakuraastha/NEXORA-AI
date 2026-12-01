"""Record a build's Trivy image scans in NEXORA's CVE history (POST /api/security/scans).

Run by deploy/gcp/deploy_on_vm.sh after the release verified, once per deployed image:

    <operator token on stdin> | python3 scripts/ci/record_scans.py --api http://BACKEND:8000 \
        REGISTRY/platform@sha256:...=.ci-evidence/cloud-platform-trivy.json ...

Each summary (scripts/ci/trivy_summary.py) is recorded under the exact digest that was deployed, not the local
image ID Trivy saw before the push. The token is read from stdin and never printed or put on a command line.
"""
import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from trivy_summary import summarize  # noqa: E402


def summary_for(reference, report, source="cloud-build"):
    image, _, digest = reference.partition("@")
    if not digest.startswith("sha256:"):
        raise ValueError(f"{reference} is not a digest reference")
    return {**summarize(report, source), "image": image, "image_digest": digest}


def post(api, token, body):
    data = json.dumps(body).encode()
    request = urllib.request.Request(api.rstrip("/") + "/api/security/scans", data=data, method="POST",
                                     headers={"Authorization": "Bearer " + token, "Content-Type": "application/json",
                                              "Content-Length": str(len(data))})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.status


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--api", required=True)
    parser.add_argument("scans", nargs="+", help="IMAGE@sha256:DIGEST=REPORT.json")
    args = parser.parse_args(argv)
    token = sys.stdin.read().strip()
    if not token:
        parser.error("operator token expected on stdin")
    failed = 0
    for item in args.scans:
        reference, _, path = item.partition("=")
        try:
            body = summary_for(reference, json.loads(Path(path).read_text()))
            status = post(args.api, token, body)
            print(json.dumps({"image": body["image"], "digest": body["image_digest"][:19], "counts": body["counts"],
                              "recorded": status in (200, 201)}))
        except (OSError, ValueError, KeyError, urllib.error.URLError) as exc:
            failed += 1
            print(json.dumps({"scan": path, "recorded": False, "error": type(exc).__name__}), file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
