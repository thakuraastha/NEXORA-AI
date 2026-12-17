"""Generation benchmark runner: drive NEXORA through its HTTP API for each spec and record every attempt.

For each spec in benchmarks/generation/specs and each repeat: save the spec's predefined scope
(POST /api/generation-plans/manual), submit the generation job with that scope approved, poll it, read NEXORA's static
results, approve the exact source (POST /api/projects/{id}/approve: NEXORA's syntax and security gate), then run the
spec's hand-written API and browser acceptance tests in the restricted validation Job
(POST /api/projects/{id}/acceptance-validation). Release is not attempted unless --attempt-release.

Every attempt - success, failure, rejection, timeout or platform error - is appended as one JSON line to
docs/research/generation-benchmark/<UTC timestamp>/attempts.jsonl. Files are never overwritten; --resume DIR continues
an interrupted run and skips (spec, repeat) pairs already recorded. An attempt interrupted mid-way is not recorded and is
run again on resume.

Environment: NEXORA_API (backend base URL; on the VM the nexora-backend Service) and NEXORA_TOKEN (an operator token;
sent only in the Authorization header, never printed or written). Standard library only, so it runs on the VM as is.
Summaries: scripts/summarize_generation_benchmark.py.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BENCHMARK = ROOT / "benchmarks" / "generation"
RESULTS = ROOT / "docs" / "research" / "generation-benchmark"
SCHEMA_VERSION = 1
# Generation job states where the benchmark stops waiting (backend/services/job_service.py, PR #77). A job that
# saved its source ends awaiting_approval (no error findings) or review_blocked (error findings block approval);
# completed is kept for jobs recorded before the lifecycle change.
GENERATED = {"awaiting_approval", "completed"}
TERMINAL_JOB = GENERATED | {"review_blocked", "failed", "cancelled", "interrupted", "recoverable"}
TELEMETRY_NOTE = (
    "NEXORA's generation job API exposes neither model call counts nor token counts; recorded as null. "
    "repair_attempts is the job's timing.admission_attempts minus one."
)


def bundle_sha256(spec_id, acceptance=None, specs=None):
    """Digest of the files the validation harness hashes (same order and framing as its bundle())."""
    acceptance = Path(acceptance or BENCHMARK / "acceptance")
    specs = Path(specs or BENCHMARK / "specs")
    digest = hashlib.sha256()
    for name, path in [
        ("pytest.ini", acceptance / "pytest.ini"),
        ("conftest.py", acceptance / "conftest.py"),
        ("support.py", acceptance / "support.py"),
        ("specs/" + spec_id + ".json", specs / (spec_id + ".json")),
        ("test_" + spec_id.replace("-", "_") + ".py", acceptance / ("test_" + spec_id.replace("-", "_") + ".py")),
    ]:
        digest.update(name.encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def load_spec(spec_id, specs=None):
    return json.loads((Path(specs or BENCHMARK / "specs") / (spec_id + ".json")).read_text())


def load_specs(only=(), specs=None):
    folder = Path(specs or BENCHMARK / "specs")
    found = [json.loads(path.read_text()) for path in sorted(folder.glob("*.json"))]
    if only:
        unknown = set(only) - {spec["id"] for spec in found}
        if unknown:
            raise SystemExit("Unknown spec ids: " + ", ".join(sorted(unknown)))
        found = [spec for spec in found if spec["id"] in only]
    return found


class ApiError(Exception):
    """NEXORA could not be reached at all (connection refused, DNS, socket timeout)."""


class Api:
    """Minimal JSON client. The token goes into the Authorization header only."""

    def __init__(self, base_url, token, timeout=30):
        self.base_url = base_url.rstrip("/")
        self._headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
        self.timeout = timeout

    def request(self, method, path, body=None, timeout=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base_url + path, data=data, method=method, headers=self._headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as response:  # nosec B310
                return response.status, _decode(response.read())
        except urllib.error.HTTPError as error:
            return error.code, _decode(error.read())
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise ApiError(type(error).__name__) from None


def _decode(raw):
    try:
        return json.loads(raw.decode() or "null")
    except ValueError:
        return {"text": raw.decode(errors="replace")[:500]}


def detail(body):
    if isinstance(body, dict):
        value = body.get("detail", body.get("message", body))
        return value if isinstance(value, str) else json.dumps(value)[:500]
    return str(body)[:500]


def stage(status, started=None, **extra):
    record = {"status": status}
    if started is not None:
        record["latency_seconds"] = round(time.monotonic() - started, 3)
    record.update({key: value for key, value in extra.items() if value is not None})
    return record


def project_name(spec, run_id, repeat):
    # ^[a-z][a-z0-9-]{1,61}$; unique per attempt so projects never collide across runs.
    return f"b-{spec['id'][:40]}-{run_id[:8]}-{repeat}".lower()


def generation_request(spec, run_id, repeat, model=None):
    """GenerateRequest fields; the plan and the job must carry identical values (backend/api/workflow.py)."""
    return {
        "project_name": project_name(spec, run_id, repeat),
        "prompt": spec["requirement"],
        "template": spec["profile"],
        "model": model,
        "strategy": "custom",
    }


def job_request(request, plan_id):
    return {**request, "plan_id": plan_id, "scope_approved": True, "approved_additions": []}


def static_result(result):
    reports = (result or {}).get("validation") or {}
    errors = [
        f"{path}: {issue.get('description', '')[:200]}"
        for path, report in reports.items()
        for issue in report.get("issues", [])
        if issue.get("severity") == "error"
    ]
    valid = bool(reports) and all(report.get("valid") for report in reports.values()) and not errors
    return ("passed" if valid else "failed"), errors[:10]


def attempt(api, spec, repeat, run_id, options, sleep=time.sleep, monotonic=time.monotonic):
    """Run one spec once through NEXORA and return the complete attempt record (never raises for NEXORA failures)."""
    web = spec["profile"] == "fastapi-web"
    stages = {name: {"status": "not_run"} for name in ["scope", "generation", "static", "approval", "runtime", "browser"]}
    if not web:
        stages["browser"] = {"status": "skipped", "reason": "API-only profile"}
    stages["release"] = {"status": "not_attempted"}
    record = {
        "schema": SCHEMA_VERSION,
        "run_id": run_id,
        "spec_id": spec["id"],
        "profile": spec["profile"],
        "repeat": repeat,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "model_requested": options.get("model"),
        "spec_sha256": hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest(),
        "acceptance_sha256": bundle_sha256(spec["id"]),
        "repair_budget": spec["repair_budget"],
        "stages": stages,
        "model_calls": None,
        "tokens": None,
        "telemetry_note": TELEMETRY_NOTE,
    }
    request = generation_request(spec, run_id, repeat, options.get("model"))
    try:
        _run(api, spec, request, record, options, sleep, monotonic)
    except ApiError as error:
        record["error"] = "NEXORA unreachable: " + str(error)
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        # An answer without the documented fields: recorded, never a crash that loses the run.
        record["error"] = f"Unexpected NEXORA response ({type(error).__name__}: {str(error)[:200]})"
    for value in stages.values():
        if value["status"] == "running":
            value.update(status="error", reason=record.get("error"))
    record["finished_at"] = datetime.now(timezone.utc).isoformat()
    classify(record, spec)
    return record


def _run(api, spec, request, record, options, sleep, monotonic):
    stages = record["stages"]
    started = monotonic()
    stages["scope"] = {"status": "running"}
    code, body = api.request("POST", "/api/generation-plans/manual", {"request": request, "scope": spec["scope"]})
    if code != 201:
        stages["scope"] = stage("failed", started, http_status=code, reason=detail(body))
        return
    plan_id = body["plan_id"]
    stages["scope"] = stage("passed", started, plan_id=plan_id)

    started = monotonic()
    stages["generation"] = {"status": "running"}
    code, body = api.request("POST", "/api/generation-jobs", job_request(request, plan_id))
    if code != 202:
        stages["generation"] = stage("failed", started, http_status=code, reason=detail(body))
        return
    job_id = body["job_id"]
    deadline = started + spec["timeout_seconds"]["generation"]
    job = body
    while job.get("status") not in TERMINAL_JOB:
        if monotonic() >= deadline:
            api.request("POST", f"/api/generation-jobs/{job_id}/cancel")
            stages["generation"] = stage(
                "timeout", started, job_id=job_id, reason=f"No result within {spec['timeout_seconds']['generation']} s; job cancelled"
            )
            return
        sleep(options.get("poll_seconds", 5))
        code, job = api.request("GET", f"/api/generation-jobs/{job_id}")
        if code != 200:
            stages["generation"] = stage("error", started, job_id=job_id, http_status=code, reason=detail(job))
            return
    result = job.get("result") or {}
    timing = result.get("timing") or {}
    admissions = timing.get("admission_attempts")
    record["repair_attempts"] = admissions - 1 if isinstance(admissions, int) else None
    record["model_used"] = result.get("model_used")
    if job["status"] not in GENERATED | {"review_blocked"}:
        stages["generation"] = stage("failed", started, job_id=job_id, job_status=job["status"], reason=job.get("message"))
        return
    stages["generation"] = stage(
        "passed", started, job_id=job_id, project_id=result.get("project_id"),
        server_seconds=timing.get("total_seconds"), admission_attempts=admissions,
    )
    project_id, version = result["project_id"], result["content_hash"]
    record["project_id"], record["content_hash"] = project_id, version

    status, errors = static_result(result)
    if job["status"] == "review_blocked" and status == "passed":
        # NEXORA's own persisted findings block approval even when the job result carries no static errors.
        status, errors = "failed", [job.get("message") or "review_blocked"]
    stages["static"] = {"status": status, "errors": errors} if errors else {"status": status}
    if status != "passed":
        return

    started = monotonic()
    stages["approval"] = {"status": "running"}
    code, body = api.request("POST", f"/api/projects/{project_id}/approve", {"content_hash": version}, timeout=180)
    if code != 200:
        stages["approval"] = stage("rejected" if code == 409 else "failed", started, http_status=code, reason=detail(body))
        return
    stages["approval"] = stage("passed", started)

    started = monotonic()
    stages["runtime"] = {"status": "running"}
    validation_timeout = spec["timeout_seconds"]["validation"]
    code, body = api.request(
        "POST",
        f"/api/projects/{project_id}/acceptance-validation",
        {"content_hash": version, "approved": True, "spec_id": spec["id"], "timeout_seconds": validation_timeout},
        timeout=validation_timeout + 180,
    )
    elapsed = round(monotonic() - started, 3)
    if code != 200 or not isinstance(body, dict):
        stages["runtime"] = stage("error", started, http_status=code, reason=detail(body))
        return
    record["validation"] = {
        key: body.get(key)
        for key in ["status", "job_name", "runner_image", "duration_seconds", "timed_out", "detail", "acceptance_spec"]
    }
    harness = body.get("stages") or {}
    image_bundle = (harness.get("acceptance_bundle") or {}).get("sha256")
    record["validation"]["acceptance_bundle_sha256"] = image_bundle
    record["validation"]["acceptance_bundle_matches_repository"] = image_bundle == record["acceptance_sha256"]
    if body.get("status") == "unavailable":
        stages["runtime"] = stage("error", started, reason=body.get("detail"))
        return
    if body.get("timed_out") and not harness:
        stages["runtime"] = {"status": "timeout", "latency_seconds": elapsed, "reason": body.get("detail")}
        return
    # The harness's own stage verdicts; its "static" stage (JS syntax, generated tests) is part of runtime here.
    sandbox_static = harness.get("static") or {"status": "not_run"}
    runtime = harness.get("runtime") or {"status": "not_run"}
    if sandbox_static.get("status") == "failed":
        runtime = {"status": "failed", "reason": "sandbox static stage: " + str(sandbox_static.get("reason"))}
    stages["runtime"] = {**runtime, "latency_seconds": elapsed, "sandbox_static": sandbox_static.get("status")}
    if spec["profile"] == "fastapi-web":
        stages["browser"] = {**(harness.get("browser") or {"status": "not_run"}), "latency_seconds": elapsed}
    harness_passed = stages["runtime"]["status"] == "passed" and stages["browser"]["status"] in {"passed", "skipped"}
    if body.get("status") != "passed" and harness_passed:
        # NEXORA's overall verdict also needs its own markers; never report a pass it did not give.
        stages["runtime"] = {**stages["runtime"], "status": "failed", "reason": "NEXORA validation verdict: " + str(body.get("status"))}
    if stages["runtime"]["status"] != "passed" or stages["browser"]["status"] not in {"passed", "skipped"}:
        return

    if options.get("attempt_release"):
        started = monotonic()
        stages["release"] = {"status": "running"}
        code, body = api.request(
            "POST", f"/api/projects/{project_id}/validate", {"content_hash": version, "approved": True}, timeout=400
        )
        if code != 200 or body.get("status") != "passed":
            stages["release"] = stage("failed", started, step="runtime-validate", http_status=code, reason=detail(body))
            return
        code, body = api.request(
            "POST", f"/api/projects/{project_id}/publish",
            {"content_hash": version, "branch": request_branch(record)}, timeout=180,
        )
        stages["release"] = stage(
            "passed" if code == 200 else "failed", started, step="publish", http_status=code,
            pull_request=(body or {}).get("pull_request_url") if isinstance(body, dict) else None,
            reason=None if code == 200 else detail(body),
        )


def request_branch(record):
    return re.sub(r"[^a-zA-Z0-9_-]", "-", f"bench-{record['spec_id']}-{record['run_id'][:8]}-{record['repeat']}")[:60]


def required_stages(profile):
    return ["scope", "generation", "static", "approval", "runtime"] + (["browser"] if profile == "fastapi-web" else [])


def classify(record, spec):
    """Outcome from the stages. A web spec succeeds only with its browser stage: API-only passes never count."""
    stages = record["stages"]
    statuses = [stages[name]["status"] for name in required_stages(spec["profile"])]
    all_passed = all(status == "passed" for status in statuses)
    repairs = record.get("repair_attempts")
    within_budget = repairs is not None and repairs <= spec["repair_budget"]
    record["timed_out"] = any(value.get("status") == "timeout" for value in stages.values())
    record["rejected"] = stages["approval"]["status"] == "rejected"
    record["platform_error"] = any(value.get("status") == "error" for value in stages.values())
    record["api_only_pass"] = spec["profile"] == "fastapi-web" and stages["runtime"]["status"] == "passed" and not all_passed
    record["within_repair_budget"] = within_budget if repairs is not None else None
    record["success"] = all_passed and within_budget
    record["full_stack_success"] = record["success"] if spec["profile"] == "fastapi-web" else None
    record["first_attempt_success"] = record["success"] and repairs == 0
    record["success_after_repair"] = record["success"] and bool(repairs)
    failed = next((name for name, status in zip(required_stages(spec["profile"]), statuses) if status != "passed"), None)
    record["failed_stage"] = failed
    if record["success"]:
        record["outcome"] = "success"
    elif all_passed:
        record["outcome"] = "over_repair_budget"
    elif record["timed_out"]:
        record["outcome"] = "timeout"
    elif record["rejected"]:
        record["outcome"] = "rejected"
    elif record["platform_error"]:
        record["outcome"] = "platform_error"
    else:
        record["outcome"] = "failed"
    return record


def utc_stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def open_run(results, resume=None, metadata=None):
    """Create a new timestamped run directory, or reopen one for --resume. Never overwrites a file."""
    if resume:
        folder = Path(resume)
        if not (folder / "run.json").is_file():
            raise SystemExit(f"{folder} is not a benchmark run directory (no run.json)")
        return folder, json.loads((folder / "run.json").read_text())
    folder = Path(results) / utc_stamp()
    folder.mkdir(parents=True, exist_ok=False)
    run = {"run_id": uuid.uuid4().hex, **(metadata or {})}
    with (folder / "run.json").open("x") as handle:
        handle.write(json.dumps(run, indent=2) + "\n")
    return folder, run


def recorded(folder):
    path = Path(folder) / "attempts.jsonl"
    if not path.is_file():
        return set()
    done = set()
    for line in path.read_text().splitlines():
        if line.strip():
            item = json.loads(line)
            done.add((item["spec_id"], item["repeat"]))
    return done


def append(folder, record):
    with (Path(folder) / "attempts.jsonl").open("a") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def run(api, specs, repeats, folder, run_meta, options, sleep=time.sleep, monotonic=time.monotonic, log=print):
    done = recorded(folder)
    for repeat in range(1, repeats + 1):
        for spec in specs:
            if (spec["id"], repeat) in done:
                continue
            record = attempt(api, spec, repeat, run_meta["run_id"], options, sleep=sleep, monotonic=monotonic)
            append(folder, record)
            log(json.dumps({key: record.get(key) for key in ["spec_id", "repeat", "outcome", "failed_stage", "repair_attempts"]}))
    return folder


def git_commit():
    head = ROOT / ".git"
    try:
        if head.is_file():  # a worktree: "gitdir: <path>"
            head = Path(head.read_text().split(":", 1)[1].strip())
        ref = (head / "HEAD").read_text().strip()
        if ref.startswith("ref: "):
            target = head / ref[5:]
            if not target.is_file() and (head / "commondir").is_file():
                target = (head / (head / "commondir").read_text().strip()).resolve() / ref[5:]
            return target.read_text().strip() if target.is_file() else None
        return ref
    except OSError:
        return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--specs", default="", help="comma-separated spec ids (default: all)")
    parser.add_argument("--repeats", type=int, default=1, help="attempts per spec")
    parser.add_argument("--model", default=None, help="Ollama model name; default: NEXORA's configured model")
    parser.add_argument("--resume", default=None, help="run directory to continue")
    parser.add_argument("--results", default=str(RESULTS))
    parser.add_argument("--poll-seconds", type=float, default=5)
    parser.add_argument("--attempt-release", action="store_true",
                        help="after a full pass, run NEXORA's runtime validation and publish a GitHub pull request")
    args = parser.parse_args(argv)
    base, token = os.environ.get("NEXORA_API"), os.environ.get("NEXORA_TOKEN")
    if not base or not token:
        parser.error("Set NEXORA_API and NEXORA_TOKEN (an operator token)")
    specs = load_specs([item for item in args.specs.split(",") if item])
    metadata = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "nexora_api": base,
        "model_requested": args.model,
        "repeats": args.repeats,
        "spec_ids": [spec["id"] for spec in specs],
        "attempt_release": args.attempt_release,
        "repository_commit": git_commit(),
        "acceptance_sha256": {spec["id"]: bundle_sha256(spec["id"]) for spec in specs},
    }
    folder, meta = open_run(args.results, args.resume, metadata)
    if args.resume and (meta.get("model_requested") != args.model or meta.get("attempt_release") != args.attempt_release):
        parser.error("--resume must use the run's original --model and --attempt-release")
    print(json.dumps({"run_directory": str(folder), "run_id": meta["run_id"]}), flush=True)
    options = {"model": args.model, "poll_seconds": args.poll_seconds, "attempt_release": args.attempt_release}
    run(Api(base, token), specs, args.repeats, folder, meta, options)
    print(json.dumps({"attempts": str(Path(folder) / "attempts.jsonl")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
