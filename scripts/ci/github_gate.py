"""Fail closed unless the exact main push passed the complete trusted NEXORA CI run.

One exception keeps deployment possible when GitHub could not run CI at all (for example an exhausted Actions
allowance: "The job was not started because recent account payments have failed..."): if the trusted run
completed without a single job having executed a step, the result is ``not_run`` and the build must run the
same verification itself (scripts/ci/cloud_ci.sh) before anything is built. A run in which any step executed
and failed is still a rejection, exactly as before.
"""
import json
import os
from pathlib import Path
import re
import sys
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


def never_started(jobs_payload):
    """True when GitHub completed the run without executing any step of any job (it could not run CI)."""
    jobs = jobs_payload.get("jobs") or []
    return bool(jobs) and all(not any(step.get("conclusion") not in {None, "skipped"} for step in job.get("steps") or [])
                              for job in jobs)


def wait_for_ci(fetch, repository, sha, timeout=1200, sleep=time.sleep, monotonic=time.monotonic, fetch_jobs=None):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        run = trusted_run(fetch(), repository, sha)
        if run and run.get("status") == "completed":
            if run.get("conclusion") != "success":
                if fetch_jobs is not None and run.get("conclusion") == "failure" and never_started(fetch_jobs(run["id"])):
                    return {"commit_sha": sha, "ci_run_id": run["id"], "ci_url": run.get("html_url"),
                            "ci_attempt": run.get("run_attempt"), "conclusion": "not_run",
                            "detail": "GitHub started no CI job for this commit; the build verifies it itself"}
                raise ValueError(f"Trusted CI rejected {sha}: run {run['id']} = {run.get('conclusion')}")
            return {"commit_sha": sha, "ci_run_id": run["id"], "ci_url": run.get("html_url"),
                    "ci_attempt": run.get("run_attempt"), "conclusion": "success"}
        sleep(min(10, max(0, deadline - monotonic())))
    raise TimeoutError("Exact main-push CI success was not observed before the gate deadline")


def deploy_ignored(path):
    # Mirrors the nexora-deploy trigger's ignoredFiles (docs/**, **/*.md): such pushes start no build.
    return path.startswith("docs/") or path.endswith(".md")


def currency(compare):
    """Is the admitted commit still what main should run? Superseded builds must not deploy.

    compare is GitHub's compare of COMMIT_SHA...main. A newer main commit that changes deployable
    files starts its own gated build, so this older one would otherwise race it onto the VM and
    could roll production back. Newer docs-only commits start no build, so this one stays current.
    """
    status = compare.get("status")
    if status == "identical":
        return {"current": True, "reason": "main is this commit"}
    if status == "ahead":
        files = compare.get("files") or []
        changed = [f.get("filename", "") for f in files]
        if len(files) < 300 and changed and all(deploy_ignored(name) for name in changed):
            return {"current": True, "reason": "newer main commits change only docs", "newer_commits": compare.get("ahead_by")}
        return {"current": False, "reason": "newer deployable main commits exist", "newer_commits": compare.get("ahead_by")}
    return {"current": False, "reason": f"commit is not an ancestor of main (status {status})"}


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "admit"
    sha, repository = os.environ.get("COMMIT_SHA", ""), os.environ.get("REPOSITORY", "")
    token = os.environ.get("NEXORA_GITHUB_CI_TOKEN", "")
    if mode not in {"admit", "current"}:
        raise ValueError("Mode must be admit or current")
    if not re.fullmatch(r"[a-f0-9]{40}", sha) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository) or not token:
        raise ValueError("Full commit SHA, repository and CI-read credential are required")

    def fetch_url(url):
        request = urllib.request.Request(url, headers={"Authorization": "Bearer " + token,
                    "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
        # Authentication, network and malformed responses fail immediately. Only the
        # normal queued/in-progress CI state is polled; failed security gates are never retried.
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.load(response)

    evidence = Path(".ci-evidence")
    evidence.mkdir(exist_ok=True)
    if mode == "admit":
        query = urllib.parse.urlencode({"head_sha": sha, "event": "push", "branch": "main", "per_page": 100})
        result = wait_for_ci(lambda: fetch_url(
            f"https://api.github.com/repos/{repository}/actions/workflows/ci.yml/runs?{query}"), repository, sha,
            fetch_jobs=lambda run_id: fetch_url(f"https://api.github.com/repos/{repository}/actions/runs/{run_id}/jobs?per_page=100"))
        if result["conclusion"] == "not_run":
            # The next commands of this build step run scripts/ci/cloud_ci.sh, and scan-built-images scans for
            # secrets; nothing is built unless they pass.
            Path(os.environ.get("CLOUD_CI_MARKER", "/workspace/cloud-ci-required")).write_text(json.dumps(result))
    else:
        result = {"commit_sha": sha, **currency(fetch_url(f"https://api.github.com/repos/{repository}/compare/{sha}...main"))}
        marker = Path(os.environ.get("SUPERSEDED_MARKER", "/workspace/superseded"))
        if not result["current"]:
            # Not a failure: the newer commit's own gated build deploys. Later steps skip on this marker.
            marker.write_text(json.dumps(result))
    (evidence / f"trusted-ci-{mode}.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
