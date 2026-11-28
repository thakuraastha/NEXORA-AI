import ast
import json
import subprocess
import sys
import tempfile
from pathlib import Path


def analyze(source, file_path="app/main.py", tools=True):
    issues = []
    counts = {"functions": 0, "classes": 0, "imports": 0, "branches": 0}

    def issue(line, category, severity, description, correction):
        issues.append(
            dict(
                file=file_path,
                line=line,
                category=category,
                severity=severity,
                description=description,
                suggested_correction=correction,
            )
        )

    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        issue(exc.lineno or 1, "syntax", "error", exc.msg, "Correct the Python syntax")
        return {"counts": counts, "issues": issues, "valid": False, "tools": {}}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            counts["functions"] += 1
            if ast.get_docstring(node) is None and not (
                file_path.startswith("tests/") and node.name.startswith("test_")
            ):
                issue(
                    node.lineno,
                    "docstring",
                    "warning",
                    f"{node.name} has no docstring",
                    "Document its purpose and inputs",
                )
            if node.end_lineno - node.lineno + 1 > 50:
                issue(node.lineno, "length", "warning", f"{node.name} exceeds 50 lines", "Extract smaller functions")
        if isinstance(node, ast.ClassDef):
            counts["classes"] += 1
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            counts["imports"] += 1
        if isinstance(
            node, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.IfExp, ast.comprehension)
        ):
            counts["branches"] += 1
        if isinstance(node, ast.BoolOp):
            counts["branches"] += len(node.values) - 1
        if isinstance(node, ast.Call):
            name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            if name in {"eval", "exec"}:
                issue(
                    node.lineno,
                    "risky-call",
                    "error",
                    f"Potentially risky {name}()",
                    "Use explicit parsing and validation instead",
                )
    reports = {}
    if tools:
        with tempfile.TemporaryDirectory(prefix="nexora-analysis-") as directory:
            path = Path(directory) / "source.py"
            path.write_text(source)
            for name, args, key in [
                ("ruff", ["check", "--no-cache", "--isolated", "--select", "E4,E7,E9,F", "--output-format=json"], None),
                ("bandit", ["-q", "-f", "json"], "results"),
            ]:
                try:
                    proc = subprocess.run(
                        [sys.executable, "-m", name, *args, str(path)],
                        capture_output=True,
                        text=True,
                        timeout=20,
                        check=False,
                    )
                    data = json.loads(proc.stdout)
                    reports[name] = {"status": "completed", "exit_code": proc.returncode}
                    for item in data if key is None else data[key]:
                        if key == "results" and file_path.startswith("tests/") and item.get("test_id") == "B101":
                            continue
                        line = item["location"]["row"] if key is None else item["line_number"]
                        description = item["message"] if key is None else item["issue_text"]
                        severity = (
                            ("error" if item.get("code", "").startswith(("F821", "F822", "F823", "E9")) else "warning")
                            if key is None
                            else ("error" if item["issue_severity"] in {"HIGH", "MEDIUM"} else "warning")
                        )
                        issue(line, name, severity, description, "Review the tool finding before approval")
                except (OSError, subprocess.TimeoutExpired, ValueError, KeyError):
                    reports[name] = {"status": "unavailable"}
    return {
        "counts": counts,
        "issues": issues,
        "valid": not any(i["severity"] == "error" for i in issues),
        "tools": reports,
    }
