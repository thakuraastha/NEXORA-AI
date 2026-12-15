"""What a GitHub Actions run actually did, and which CI verified main.

A run GitHub reports as ``failure`` without executing a single step (for example while the account's Actions
are blocked) tested nothing: it is reported as ``not_run``, never as a failed test. When Actions cannot run,
Cloud Build runs the same gate (scripts/ci/cloud_ci.sh) and posts its result to the commit as a check run,
so the verified CI result of main is read from those check runs.
"""
import re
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


# STB-5: scripts/ci/run.py classifies every failed CI command and records it in .ci-evidence/events.jsonl, which
# the workflow uploads as the ci-evidence-* artifact. These categories say whether a quality gate judged the change
# and rejected it, or the CI infrastructure failed before any gate could judge it.
QUALITY_GATE = {"test_failure", "security_gate"}
INFRASTRUCTURE = {"resource_exhaustion", "architecture", "authentication", "network", "timeout", "cancelled"}
# Commands that are gates by design: a plain non-zero exit (category command_failure) is their verdict.
GATE_STEPS = re.compile(r"(security-exceptions|ast|ruff|pytest|app-pytest|bandit-[\w-]+|kyverno-policies|kubeconform|trivy-[\w-]+|"
                        r"terraform-fmt|terraform-validate|helm-lint[\w-]*|gitleaks|security-controls|container-health)")
EVIDENCE_ARTIFACT = re.compile(r"(ci|delivery)-evidence")
MAX_ARTIFACT_BYTES = 40 * 1024 * 1024  # the evidence zip holds logs and scan JSON; larger is not read
MAX_ARTIFACTS = 4
_failures = {}  # (run id, attempt, updated_at) -> failure detail; a completed attempt's jobs and artifacts never change


def failure_class(record):
    """("quality_gate" | "infrastructure" | "undetermined", reason) for one classified step record."""
    category, step, code = record.get("category", ""), str(record.get("step", "")), record.get("exit_code")
    if category in QUALITY_GATE:
        return "quality_gate", f"{step} was rejected by its check ({category})"
    if category in INFRASTRUCTURE:
        return "infrastructure", f"{step} failed for an infrastructure reason ({category})"
    if code == 127:
        return "infrastructure", f"{step} could not start its command (exit code 127)"
    if category == "command_failure" and GATE_STEPS.fullmatch(step):
        return "quality_gate", f"{step} is a gate and exited {code} (its rejection verdict)"
    return "undetermined", f"{step} failed ({category or 'unclassified'}, exit code {code}); the record does not say whether a gate rejected the change"


def failed_steps(jobs_payload):
    """[{"job", "step", "number"}] of the failed steps GitHub reports, first failure first."""
    found = []
    for job in (jobs_payload or {}).get("jobs") or []:
        if job.get("conclusion") not in {"failure", "timed_out"}:
            continue
        steps = [s for s in job.get("steps") or [] if s.get("conclusion") in {"failure", "timed_out"}]
        found += [{"job": job.get("name", "?"), "step": s.get("name", "?"), "number": s.get("number")} for s in steps] or [
            {"job": job.get("name", "?"), "step": None, "number": None}]
    return found


def evidence_records(archive):
    """Failed step records from one evidence artifact (zip bytes): the events.jsonl lines of run.py with a non-zero
    exit, and the CD's delivery-failure.json. Malformed lines are skipped, never guessed at."""
    import io
    import json
    import zipfile

    records = []
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        for info in bundle.infolist():
            base = info.filename.rsplit("/", 1)[-1]
            if base not in {"events.jsonl", "delivery-failure.json"} or info.file_size > 2 * 1024 * 1024:
                continue
            text = bundle.read(info).decode("utf-8", errors="replace")
            for line in text.splitlines() if base == "events.jsonl" else [text]:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if isinstance(item, dict) and (item.get("exit_code") or base == "delivery-failure.json"):
                    records.append({"step": str(item.get("step") or base.removesuffix(".json"))[:80],
                                    "category": str(item.get("category") or "")[:64], "exit_code": item.get("exit_code"),
                                    "job": str(item.get("job") or "")[:80]})
    return records


def failure_detail(run, fetch_jobs, fetch_artifacts, download):
    """What a failed run actually failed at: GitHub's failed job and step, and the STB-5 classification of the
    failed command from the run's evidence artifact. Each source that cannot be read is named, never filled in.
    Cached per completed run attempt once every source was read (an unreadable source is retried next time);
    at most MAX_ARTIFACTS artifacts are read."""
    key = (run["id"], run.get("run_attempt"), run.get("updated_at"))
    with _lock:
        known = _failures.get(key)
    if known is not None:
        return known
    detail = {"run_id": run["id"], "workflow": run.get("name", ""), "failed_steps": [], "classification": None,
              "artifact": None, "failure_class": "undetermined", "sources": {}}
    try:
        detail["failed_steps"] = failed_steps(fetch_jobs(run["id"]))[:5]
        detail["sources"]["jobs"] = "read"
    except Exception as exc:
        detail["sources"]["jobs"] = f"unavailable ({type(exc).__name__})"
    try:
        failed_jobs = {s["job"].split(" ")[0] for s in detail["failed_steps"]}
        artifacts = [a for a in (fetch_artifacts(run["id"]) or {}).get("artifacts") or []
                     if EVIDENCE_ARTIFACT.match(a.get("name", "")) and not a.get("expired")
                     and (a.get("size_in_bytes") or 0) <= MAX_ARTIFACT_BYTES]
        # The failed job's own evidence first (ci-evidence-<job>-...).
        artifacts.sort(key=lambda a: not any(a.get("name", "").startswith(f"ci-evidence-{job}-") for job in failed_jobs))
        for artifact in artifacts[:MAX_ARTIFACTS]:
            records = evidence_records(download(artifact["archive_download_url"]))
            if records:
                detail["classification"], detail["artifact"] = records[0], artifact.get("name")
                break
        detail["sources"]["artifact"] = "read" if detail["classification"] else (
            "no failed step recorded" if artifacts else "no evidence artifact")
    except Exception as exc:
        detail["sources"]["artifact"] = f"unavailable ({type(exc).__name__})"
    if detail["classification"]:
        detail["failure_class"], detail["reason"] = failure_class(detail["classification"])
    else:
        detail["reason"] = "no classified failed step was available"
    if not any(str(v).startswith("unavailable") for v in detail["sources"].values()):
        with _lock:
            if len(_failures) > 500:
                _failures.clear()
            _failures[key] = detail
    return detail


def failure_log(run, detail):
    """The evidence the CI incident is diagnosed from (deterministically: rag_service CI signatures)."""
    step = (detail.get("failed_steps") or [{}])[0]
    where = (f"job {step.get('job')}, step '{step.get('step')}'" if step.get("step") else
             f"job {step.get('job')}, step 'unknown'" if step.get("job") else "job unknown, step 'unknown'")
    lines = [f"CI run {run['id']} ({run.get('name', 'workflow')}) on {run.get('head_branch')} failed at {where}.",
             # The commit title is left out: free text such as "Fix OOMKilled" would match a workload signature.
             f"commit {str(run.get('head_sha') or '')[:40]}"]
    record = detail.get("classification")
    if record:
        verdict = {"quality_gate": "quality gate rejection", "infrastructure": "infrastructure failure"}.get(
            detail["failure_class"], "undetermined")
        lines.append(f"CI failure classification (artifact {detail.get('artifact')}): step '{record['step']}' exit code "
                     f"{record.get('exit_code')} category {record['category']} -> {verdict}; {detail.get('reason', '')}")
    else:
        lines.append("CI failure classification unavailable: " + "; ".join(f"{k} {v}" for k, v in detail.get("sources", {}).items()))
    return "\n".join(lines)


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
