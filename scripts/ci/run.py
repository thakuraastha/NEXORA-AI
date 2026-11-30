"""Run one CI command without a shell or retries; retain redacted, RAG-ready evidence."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time


class Cancelled(Exception):
    """The CI job was cancelled or timed out at the job level (SIGTERM/SIGINT)."""


def stop_group(process, grace=10):
    """Terminate the command's whole process group, then kill whatever ignores SIGTERM."""
    for signum, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 5)):
        try:
            os.killpg(process.pid, signum)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


def redact(text):
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    for key, value in os.environ.items():
        if re.search(r"TOKEN|PASSWORD|SECRET|API_KEY", key) and len(value) >= 8:
            text = text.replace(value, "[REDACTED]")
    text = re.sub(r"(?i)(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|sk-[A-Za-z0-9_-]{12,})", "[REDACTED]", text)
    return re.sub(r"(?i)(authorization[\"'\s:=]+bearer\s+)[^\s\"']+", r"\1[REDACTED]", text)


def classify(output, code):
    if code == 0:
        return "passed"
    if code == 124:
        return "timeout"
    if code == 130:
        return "cancelled"
    for name, pattern in [
        ("resource_exhaustion", r"no space left|oomkilled|out of memory"),
        ("architecture", r"exec format error"),
        ("authentication", r"unauthorized|authentication required|permission denied|403 forbidden"),
        ("security_gate", r"forbidden (exec|eval)|CVE-\d|Issue: \[B\d|Secret detected"),
        ("network", r"TLS handshake timeout|connection reset|temporary failure in name resolution|HTTP Error (429|502|503|504)"),
        ("test_failure", r"FAILED |AssertionError|FAILURES"),
    ]:
        if re.search(pattern, output, flags=re.I):
            return name
    return "command_failure"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", required=True)
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or not re.fullmatch(r"[a-zA-Z0-9_-]+", args.name) or not 1 <= args.timeout <= 1800:
        parser.error("A safe step name, command and timeout in 1..1800 are required")
    directory = Path(os.getenv("CI_EVIDENCE_DIR", ".ci-evidence"))
    directory.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    lines, code, process, reader = [], 1, None, None

    def pump(stream):
        # Each line is redacted before it reaches the live job log or the evidence file.
        for raw in iter(stream.readline, b""):
            line = redact(raw.decode("utf-8", errors="replace"))
            lines.append(line)
            sys.stdout.write(line)
            sys.stdout.flush()

    def stop(signum, frame):
        raise Cancelled(signum)

    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, stop)
    try:
        # Own process group: a timeout or job cancellation stops the whole tree (docker CLI,
        # shell children), not only the direct child, so no orphan keeps the pipe open.
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        reader = threading.Thread(target=pump, args=(process.stdout,), daemon=True)
        reader.start()
        code = process.wait(timeout=args.timeout)
    except subprocess.TimeoutExpired:
        code = 124
    except Cancelled:
        code = 130
    except OSError as exc:
        code = 127
        lines.append(redact(str(exc)) + "\n")
    finally:
        if process is not None and process.poll() is None:
            stop_group(process)
        if reader is not None:
            reader.join(timeout=10)
    clean = "".join(lines)
    (directory / f"{args.name}.log").write_text(clean)
    record = {
        "schema_version": 1, "step": args.name, "exit_code": code,
        "category": classify(clean, code), "attempts": 1,
        "duration_seconds": round(time.monotonic() - started, 3),
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "commit_sha": os.getenv("GITHUB_SHA", os.getenv("COMMIT_SHA", "")),
        "run_id": os.getenv("GITHUB_RUN_ID", os.getenv("BUILD_ID", "")),
        "run_attempt": os.getenv("GITHUB_RUN_ATTEMPT", ""),
        "job": os.getenv("GITHUB_JOB", ""),
    }
    with (directory / "events.jsonl").open("a") as stream:
        stream.write(json.dumps(record) + "\n")
    if code:
        # POST this JSON to the existing /api/diagnose endpoint with workspace auth.
        # No automatic LLM call, credential forwarding or live application mutation.
        tail = "\n".join(clean.splitlines()[-300:])[-24000:]
        (directory / f"{args.name}-diagnosis.json").write_text(json.dumps({
            "log": json.dumps(record) + "\n" + tail, "project_id": None,
        }, indent=2))
    print(json.dumps(record), flush=True)
    return code if 0 <= code <= 255 else 1


if __name__ == "__main__":
    raise SystemExit(main())
