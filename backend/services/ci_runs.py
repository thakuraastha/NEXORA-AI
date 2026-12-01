"""What a GitHub Actions run actually did, and which CI verified main.

A run GitHub reports as ``failure`` without executing a single step (for example while the account's Actions
are blocked) tested nothing: it is reported as ``not_run``, never as a failed test. When Actions cannot run,
Cloud Build runs the same gate (scripts/ci/cloud_ci.sh) and posts its result to the commit as a check run,
so the verified CI result of main is read from those check runs.
"""
import threading

NOT_RUN_DETAIL = ("GitHub did not start any step of this run, so nothing was tested here; "
                  "Cloud Build runs the same checks for main (see Verified CI)")
CLOUD_BUILD_APP = "google-cloud-build"
DECISIVE = {"success", "failure", "timed_out"}  # cancelled or skipped builds verified nothing
_lock = threading.Lock()
_never_started = {}  # run id -> bool; a completed run's jobs never change


def never_started(jobs_payload):
    """True when GitHub completed the run without executing any step of any job."""
    jobs = (jobs_payload or {}).get("jobs") or []
    return bool(jobs) and all(not any(step.get("conclusion") not in {None, "skipped"} for step in job.get("steps") or [])
                              for job in jobs)


def classify(runs, fetch_jobs):
    """Relabel completed failures that executed no step as ``not_run``; other runs are returned unchanged.
    ``fetch_jobs(run_id)`` returns GitHub's jobs payload; it is called at most once per run per process."""
    result = []
    for run in runs:
        if run.get("status") == "completed" and run.get("conclusion") == "failure":
            with _lock:
                known = _never_started.get(run["id"])
            if known is None:
                try:
                    known = never_started(fetch_jobs(run["id"]))
                except Exception:  # unreadable jobs: keep GitHub's own conclusion
                    known = False
                else:
                    with _lock:
                        if len(_never_started) > 2000:
                            _never_started.clear()
                        _never_started[run["id"]] = known
            if known:
                run = {**run, "conclusion": "not_run", "github_conclusion": "failure", "detail": NOT_RUN_DETAIL}
        result.append(run)
    return result


def executed(runs):
    """Runs that actually ran: never-started (not_run) and skipped runs tested nothing and have no result."""
    return [r for r in runs if r.get("conclusion") not in {"not_run", "skipped"}]


def cloud_builds(request, branch="main", commits=10):
    """Cloud Build's CI/CD result for each recent commit of ``branch`` it built (newest first). Commits it did
    not build (documentation-only pushes) and builds still waiting or running are not listed."""
    results = []
    for commit in request("GET", "commits", params={"sha": branch, "per_page": commits}):
        checks = request("GET", f"commits/{commit['sha']}/check-runs", params={"per_page": 100}).get("check_runs", [])
        for check in checks:
            if (check.get("app") or {}).get("slug") == CLOUD_BUILD_APP and check.get("status") == "completed" \
                    and check.get("conclusion") in DECISIVE:
                results.append({"commit_sha": commit["sha"], "branch": branch, "conclusion": check["conclusion"],
                                "workflow": "Cloud Build CI/CD", "url": check.get("details_url") or check.get("html_url"),
                                "completed_at": check.get("completed_at"),
                                "message": (commit.get("commit") or {}).get("message", "").splitlines()[0][:120]})
                break
    return results


def verified_ci(request, branch="main", commits=15):
    """The newest decisive CI result on ``branch``: Cloud Build's check run, or an executed NEXORA CI run.

    Commits whose build was not needed (documentation-only pushes start no build) are skipped, not counted.
    Returns None when no decisive result is found in the last ``commits`` commits."""
    history = request("GET", "commits", params={"sha": branch, "per_page": commits})
    for commit in history:
        sha = commit["sha"]
        checks = request("GET", f"commits/{sha}/check-runs", params={"per_page": 100}).get("check_runs", [])
        for check in checks:
            app = (check.get("app") or {}).get("slug")
            executed = app == CLOUD_BUILD_APP or (app == "github-actions" and check.get("name") == "verify")
            if executed and check.get("status") == "completed" and check.get("conclusion") in DECISIVE:
                return {"branch": branch, "commit_sha": sha, "conclusion": check["conclusion"],
                        "source": "Cloud Build" if app == CLOUD_BUILD_APP else "GitHub Actions",
                        "check": check.get("name"), "url": check.get("details_url") or check.get("html_url"),
                        "completed_at": check.get("completed_at"),
                        "message": (commit.get("commit") or {}).get("message", "").splitlines()[0][:120]}
    return None
