"""Fail closed unless the exact main push passed the complete trusted NEXORA CI run."""
import json
import os
from pathlib import Path
import re
import time
import urllib.parse
import urllib.request


def trusted_run(payload, repository, sha):
    candidates = [r for r in payload.get("workflow_runs", []) if
                  r.get("head_sha") == sha and r.get("event") == "push" and r.get("head_branch") == "main"
                  and r.get("path") == ".github/workflows/ci.yml"
                  and (r.get("head_repository") or {}).get("full_name", "").lower() == repository.lower()
                  and (r.get("repository") or {}).get("full_name", "").lower() == repository.lower()]
    return max(candidates, key=lambda r: (r.get("run_number", 0), r.get("id", 0)), default=None)


def wait_for_ci(fetch, repository, sha, timeout=1200, sleep=time.sleep, monotonic=time.monotonic):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        run = trusted_run(fetch(), repository, sha)
        if run and run.get("status") == "completed":
            if run.get("conclusion") != "success":
                raise ValueError(f"Trusted CI rejected {sha}: run {run['id']} = {run.get('conclusion')}")
            return {"commit_sha": sha, "ci_run_id": run["id"], "ci_url": run.get("html_url"),
                    "ci_attempt": run.get("run_attempt"), "conclusion": "success"}
        sleep(min(10, max(0, deadline - monotonic())))
    raise TimeoutError("Exact main-push CI success was not observed before the gate deadline")


def main():
    sha, repository = os.environ.get("COMMIT_SHA", ""), os.environ.get("REPOSITORY", "")
    token = os.environ.get("NEXORA_GITHUB_CI_TOKEN", "")
    if not re.fullmatch(r"[a-f0-9]{40}", sha) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository) or not token:
        raise ValueError("Full commit SHA, repository and CI-read credential are required")
    query = urllib.parse.urlencode({"head_sha": sha, "event": "push", "branch": "main", "per_page": 100})
    url = f"https://api.github.com/repos/{repository}/actions/workflows/ci.yml/runs?{query}"

    def fetch():
        request = urllib.request.Request(url, headers={"Authorization": "Bearer " + token,
                    "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
        # Authentication, network and malformed responses fail immediately. Only the
        # normal queued/in-progress CI state is polled; failed security gates are never retried.
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.load(response)

    result = wait_for_ci(fetch, repository, sha)
    Path(".ci-evidence").mkdir(exist_ok=True)
    Path(".ci-evidence/trusted-ci.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
