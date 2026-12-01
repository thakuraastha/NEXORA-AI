"""CI runs GitHub never started are 'not run', and the verified CI of main comes from the CI that ran."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend.services import ci_runs

NEVER_STARTED = {"jobs": [{"name": "verify", "conclusion": "failure", "steps": []},
                          {"name": "secrets", "conclusion": "failure", "steps": []}]}
TESTS_FAILED = {"jobs": [{"name": "verify", "conclusion": "failure",
                          "steps": [{"name": "Ruff linting", "conclusion": "success"},
                                    {"name": "Pytest", "conclusion": "failure"}]}]}


@pytest.fixture(autouse=True)
def fresh_cache():
    ci_runs._never_started.clear()


def run(run_id, conclusion="failure", branch="feature/x"):
    return {"id": run_id, "status": "completed", "conclusion": conclusion, "head_branch": branch}


def test_a_failure_that_executed_no_step_is_not_run_and_a_real_failure_stays_failed():
    jobs = {1: NEVER_STARTED, 2: TESTS_FAILED}
    calls = []

    def fetch(run_id):
        calls.append(run_id)
        return jobs[run_id]

    first = ci_runs.classify([run(1), run(2), run(3, "success")], fetch)
    assert [r["conclusion"] for r in first] == ["not_run", "failure", "success"]
    assert first[0]["github_conclusion"] == "failure" and "nothing was tested" in first[0]["detail"]
    ci_runs.classify([run(1), run(2)], fetch)
    assert calls == [1, 2], "a completed run's jobs are read once, and successes are never looked up"


def test_unreadable_jobs_keep_githubs_conclusion():
    def broken(run_id):
        raise RuntimeError("GitHub unavailable")

    assert ci_runs.classify([run(5)], broken)[0]["conclusion"] == "failure"


def test_only_skipped_steps_still_count_as_never_started():
    payload = {"jobs": [{"steps": [{"name": "Set up job", "conclusion": "skipped"}]}]}
    assert ci_runs.never_started(payload) and not ci_runs.never_started({"jobs": []})


def commit(sha, message="change"):
    return {"sha": sha, "commit": {"message": message + "\n\nbody"}}


def check(name, app, conclusion, status="completed"):
    return {"name": name, "app": {"slug": app}, "status": status, "conclusion": conclusion,
            "details_url": f"https://ci/{name}", "completed_at": "2026-12-01T20:10:00Z"}


def pairs_for(checks, order, messages=None):
    def request(method, path, params=None):
        if path == "commits":
            return [commit(sha, (messages or {}).get(sha, "change")) for sha in order]
        return {"check_runs": checks[path.split("/")[1]]}

    return ci_runs.commit_checks(request)


def test_verified_ci_is_the_newest_decisive_result_skipping_docs_only_and_pending_builds():
    checks = {
        "c3": [check("prepare-delivery", "github-actions", "skipped")],            # docs-only push: no build
        "c2": [check("nexora-deploy (p)", "google-cloud-build", None, "queued")],  # awaiting approval
        "c1": [check("nexora-deploy (p)", "google-cloud-build", "success")],
    }
    result = ci_runs.verified_ci(pairs_for(checks, ["c3", "c2", "c1"], {"c1": "Ship it"}), lambda job: True)
    assert result["commit_sha"] == "c1" and result["conclusion"] == "success"
    assert result["source"] == "Cloud Build" and result["message"] == "Ship it"


def test_verified_ci_reports_a_real_failure_but_not_a_verify_job_github_never_started():
    ran = {**check("verify", "github-actions", "failure"), "id": 11}
    never = {**check("verify", "github-actions", "failure"), "id": 12}
    executed = {11: True, 12: False}
    assert ci_runs.verified_ci(pairs_for({"c1": [ran]}, ["c1"]), executed.get)["conclusion"] == "failure"
    # GitHub lists the never-started verify job first; Cloud Build's real result on the same commit wins.
    both = {"c1": [never, check("nexora-deploy (p)", "google-cloud-build", "success")]}
    assert ci_runs.verified_ci(pairs_for(both, ["c1"]), executed.get)["source"] == "Cloud Build"
    assert ci_runs.verified_ci(pairs_for({"c1": [never]}, ["c1"]), executed.get) is None


def test_watchdog_does_not_open_a_ci_incident_for_a_run_github_never_started(client):
    from backend.core.database import get_db
    from backend.main import app
    from backend.models.tables import OperationalEvent
    from backend.services import watchdog

    now = datetime.now(timezone.utc)
    runs = {"workflow_runs": [{"id": 7, "status": "completed", "conclusion": "failure", "head_branch": "feature/y",
                               "display_title": "blocked", "created_at": (now - timedelta(minutes=5)).isoformat(),
                               "updated_at": (now - timedelta(minutes=4)).isoformat(), "html_url": "u7",
                               "head_sha": "d" * 40}]}

    def request(method, path, params=None):
        return NEVER_STARTED if path.endswith("/jobs") else runs

    db = next(app.dependency_overrides[get_db]())
    watchdog.cycle(db, {"ci"}, github=SimpleNamespace(request=request), escalate=lambda *a: None)
    assert db.query(OperationalEvent).filter_by(kind="ci_failed").count() == 0


def test_only_runs_that_executed_are_listed():
    runs = [run(1, "not_run"), run(2, "skipped"), run(3, "success"), run(4, "failure")]
    assert [r["id"] for r in ci_runs.executed(runs)] == [3, 4], "a real failure is never hidden"


def test_pipeline_listing_leaves_out_runs_that_never_executed_unless_asked(client, monkeypatch):
    from backend.api import pipelines

    class Runs:
        def runs(self):
            return [run(1, "not_run"), run(2, "skipped"), {**run(3, "success"), "head_sha": "a" * 40}]

        def normalize(self, item):
            return {"run_id": item["id"], "conclusion": item["conclusion"]}

    monkeypatch.setattr(pipelines, "GitHubService", Runs)
    assert [r["run_id"] for r in client.get("/api/pipelines").json()] == [3]
    assert len(client.get("/api/pipelines", params={"include_not_run": True}).json()) == 3


def test_cloud_builds_lists_each_built_commit_once_newest_first():
    checks = {"c3": [check("prepare-delivery", "github-actions", "skipped")],
              "c2": [check("nexora-deploy (p)", "google-cloud-build", "success")],
              "c1": [check("nexora-deploy (p)", "google-cloud-build", "failure"),
                     check("nexora-deploy (p)", "google-cloud-build", "success")]}
    builds = ci_runs.cloud_builds(pairs_for(checks, ["c3", "c2", "c1"], {"c2": "Ship"}))
    assert [(b["commit_sha"], b["conclusion"]) for b in builds] == [("c2", "success"), ("c1", "failure")]
    assert builds[0]["workflow"] == "Cloud Build CI/CD" and builds[0]["message"] == "Ship"


def test_snapshot_serves_the_last_value_at_once_and_refreshes_in_the_background():
    import threading
    import time

    snapshot = ci_runs.Snapshot(ttl=0)
    calls, release = [], threading.Event()

    def compute():
        calls.append(1)
        if len(calls) > 1:
            release.wait(2)  # a slow GitHub
        return len(calls)

    assert snapshot.get("k", compute) == 1                 # first read computes inline
    started = time.monotonic()
    assert snapshot.get("k", compute) == 1                 # stale: served at once, refresh started
    assert time.monotonic() - started < 0.5
    release.set()
    for _ in range(50):
        if snapshot.get("k", lambda: 99) == 2:
            break
        time.sleep(0.02)
    assert snapshot.get("k", lambda: 99) in {2, 99} and len(calls) == 2


def test_a_failed_refresh_keeps_the_last_good_value():
    import time

    snapshot = ci_runs.Snapshot(ttl=0)
    assert snapshot.get("k", lambda: "good") == "good"

    def broken():
        raise RuntimeError("GitHub down")

    snapshot.get("k", broken)
    time.sleep(0.1)
    assert snapshot.values["k"][1] == "good" and not snapshot.refreshing
