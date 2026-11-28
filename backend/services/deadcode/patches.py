"""Deterministic proposals only: scanned source is never changed or executed."""

import ast
import difflib
import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from .analyzer import digest, source_lines, parse_file


def unified(original, after, path):
    lines = []
    for line in difflib.unified_diff(
        source_lines(original, keepends=True),
        source_lines(after, keepends=True),
        fromfile="a/" + path,
        tofile="b/" + path,
        n=3,
    ):
        lines.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(lines)


def propose(sources, findings):
    intervals = {}
    for finding in findings:
        node = finding["symbol"]
        path = node["file"]
        start, end = node["start_line"] - 1, node["end_line"]
        if digest("\n".join(source_lines(sources[path])[start:end])) != node["fingerprint"]:
            raise ValueError("Source fingerprint mismatch")
        for other_start, other_end in intervals.get(path, []):
            if start < other_end and end > other_start:
                raise ValueError("Overlapping or nested removals must be reviewed separately")
        intervals.setdefault(path, []).append((start, end))
    modified = {}
    diffs = []
    checks = []
    for path, ranges in intervals.items():
        original = sources[path]
        lines = source_lines(original, keepends=True)
        for start, end in sorted(ranges, reverse=True):
            indent = lines[start][: len(lines[start]) - len(lines[start].lstrip())]
            try:
                ast.parse("".join(lines[:start] + lines[end:]), filename=path)
            except SyntaxError:
                # Removing the symbol would empty its enclosing block; keep the block valid.
                lines[start:end] = [indent + "pass\n"]
                continue
            del lines[start:end]
            # Collapse the doubled blank-line gap the removal leaves behind.
            while 0 < start < len(lines) and not lines[start].strip() and not lines[start - 1].strip():
                del lines[start]
            if start == 0:
                while lines and not lines[0].strip():
                    del lines[0]
            if start >= len(lines):
                while lines and not lines[-1].strip():
                    lines.pop()
        after = "".join(lines)
        ast.parse(after, filename=path)
        remaining = {node["identity"] for node in parse_file(path, after)["symbols"]}
        if any(
            finding["symbol"]["file"] == path and finding["symbol"]["identity"] in remaining for finding in findings
        ):
            raise ValueError(
                "Selected symbol still exists after removal; review duplicate definitions or source ranges"
            )
        modified[path] = after
        diffs.append(unified(original, after, path))
        checks.append({"file": path, "check": "reparse", "status": "passed"})
    return modified, "".join(diffs), checks


def validate(sources, modified):
    checks = []
    git = shutil.which("git")
    if git:
        with tempfile.TemporaryDirectory(prefix="nexora-patch-") as temporary:
            for path in modified:
                target = Path(temporary) / path
                if not target.resolve().is_relative_to(Path(temporary).resolve()):
                    raise ValueError("Unsafe proposal path")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(sources[path])
            diff = "".join(unified(sources[path], after, path) for path, after in modified.items())
            try:
                check = subprocess.run(
                    [git, "apply", "--check", "-"],
                    input=diff,
                    cwd=temporary,
                    text=True,
                    capture_output=True,
                    timeout=15,
                )
                checks.append(
                    {
                        "check": "patch_applicability",
                        "status": "passed" if check.returncode == 0 else "failed",
                        "detail": check.stderr[:1000],
                    }
                )
                if check.returncode == 0:
                    applied = subprocess.run(
                        [git, "apply", "-"], input=diff, cwd=temporary, text=True, capture_output=True, timeout=15
                    )
                    same = applied.returncode == 0 and all(
                        (Path(temporary) / path).read_text() == after for path, after in modified.items()
                    )
                    checks.append({"check": "combined_patch_result", "status": "passed" if same else "failed"})
            except (OSError, subprocess.TimeoutExpired):
                checks.append({"check": "patch_applicability", "status": "unavailable"})
    else:
        checks.append({"check": "patch_applicability", "status": "unavailable"})
    for path, source in modified.items():
        try:
            ast.parse(source, filename=path)
            compile(source, path, "exec")
            checks.append({"file": path, "check": "syntax_without_execution", "status": "passed"})
        except (SyntaxError, ValueError) as exc:
            checks.append({"file": path, "check": "syntax_without_execution", "status": "failed", "detail": str(exc)})
        for label, module, args in [
            (
                "ruff",
                "ruff",
                ["check", "--no-cache", "--isolated", "--output-format", "json", "--stdin-filename", path, "-"],
            ),
            ("format", "ruff", ["format", "--no-cache", "--isolated", "--check", "--stdin-filename", path, "-"]),
            ("bandit", "bandit", ["-q", "-f", "json", "-"]),
        ]:
            if importlib.util.find_spec(module):
                try:
                    result = subprocess.run(
                        [sys.executable, "-m", module, *args], input=source, capture_output=True, text=True, timeout=20
                    )
                    checks.append(
                        {
                            "file": path,
                            "check": label,
                            "status": "passed"
                            if result.returncode == 0
                            else "advisory"
                            if label == "format"
                            else "failed",
                            "detail": result.stdout[:4000],
                        }
                    )
                except (OSError, subprocess.TimeoutExpired):
                    checks.append({"file": path, "check": label, "status": "unavailable"})
            else:
                checks.append({"file": path, "check": label, "status": "unavailable"})
    checks.extend(
        [
            {
                "check": "targeted_tests",
                "status": "unavailable",
                "detail": "Scanned code is never executed on the host. Run reviewed patches in the existing isolated test environment.",
            },
            {
                "check": "type_check",
                "status": "unavailable",
                "detail": "No configured project type-check contract for arbitrary scan inputs",
            },
        ]
    )
    return {
        "state": "static_checks_failed"
        if any(c["status"] == "failed" for c in checks)
        else "applicable_not_behaviorally_tested",
        "checks": checks,
        "tested": False,
    }
