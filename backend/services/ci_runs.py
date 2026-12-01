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


def commit_checks(request, branch="main", commits=10):
    """[(commit, check runs)] for the newest ``commits`` commits of ``branch``; the per-commit look-ups run in
    parallel (one GitHub request each), so the whole read costs about one round trip."""
    from concurrent.futures import ThreadPoolExecutor

    history = request("GET", "commits", params={"sha": branch, "per_page": commits})

    def checks(commit):
        return request("GET", f"commits/{commit['sha']}/check-runs", params={"per_page": 100}).get("check_runs", [])

    with ThreadPoolExecutor(max_workers=6) as pool:
        return list(zip(history, pool.map(checks, history)))


def _summary(commit, check, branch):
    return {"branch": branch, "commit_sha": commit["sha"], "conclusion": check["conclusion"],
            "url": check.get("details_url") or check.get("html_url"), "completed_at": check.get("completed_at"),
            "check": check.get("name"), "message": (commit.get("commit") or {}).get("message", "").splitlines()[0][:120]}


def _decisive(check, app):
    return ((check.get("app") or {}).get("slug") == app and check.get("status") == "completed"
            and check.get("conclusion") in DECISIVE)


def cloud_builds(pairs, branch="main"):
    """Cloud Build's CI/CD result for each commit it built (newest first). Commits it did not build
    (documentation-only pushes) and builds still waiting or running are not listed."""
    results = []
    for commit, checks in pairs:
        check = next((c for c in checks if _decisive(c, CLOUD_BUILD_APP)), None)
        if check:
            results.append({**_summary(commit, check, branch), "workflow": "Cloud Build CI/CD"})
    return results


def verified_ci(pairs, job_executed, branch="main"):
    """The newest decisive CI result on ``branch``: Cloud Build's check run, else GitHub Actions' verify job
    when it actually ran (``job_executed(check id)``; a check run's id is its job's id). A verify job GitHub
    never started is not a result. Commits nothing verified (documentation-only pushes) are skipped."""
    for commit, checks in pairs:
        cloud = next((c for c in checks if _decisive(c, CLOUD_BUILD_APP)), None)
        if cloud:
            return {**_summary(commit, cloud, branch), "source": "Cloud Build"}
        actions = next((c for c in checks if c.get("name") == "verify" and _decisive(c, "github-actions")), None)
        if actions and (actions["conclusion"] == "success" or job_executed(actions["id"])):
            return {**_summary(commit, actions, branch), "source": "GitHub Actions"}
    return None


class Snapshot:
    """A value recomputed at most every ``ttl`` seconds. A stale value is served at once while one background
    thread refreshes it, so readers never wait on GitHub after the first read; a failed refresh keeps the last
    good value. Only the first read of a key (or after clear()) computes inline."""

    def __init__(self, ttl):
        self.ttl, self.lock, self.values, self.refreshing = ttl, threading.Lock(), {}, set()

    def clear(self):
        with self.lock:
            self.values.clear()

    def forget(self, kind):
        """Drop every value of one kind (the first element of its key), e.g. after an action changed it."""
        with self.lock:
            for key in [k for k in self.values if k[0] == kind]:
                del self.values[key]

    def get(self, key, compute):
        import time

        with self.lock:
            entry = self.values.get(key)
            stale = entry is not None and time.monotonic() - entry[0] > self.ttl
            start = stale and key not in self.refreshing
            if start:
                self.refreshing.add(key)
        if entry is None:
            value = compute()
            with self.lock:
                self.values[key] = (time.monotonic(), value)
            return value
        if start:
            threading.Thread(target=self._refresh, args=(key, compute), daemon=True).start()
        return entry[1]

    def _refresh(self, key, compute):
        import logging
        import time

        try:
            value = compute()
            with self.lock:
                self.values[key] = (time.monotonic(), value)
        except Exception as exc:
            logging.getLogger("nexora.ci").warning("CI snapshot %s not refreshed: %s", key[0], type(exc).__name__)
        finally:
            with self.lock:
                self.refreshing.discard(key)


SNAPSHOTS = Snapshot(ttl=60)
