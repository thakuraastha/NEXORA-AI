import ast
import io
import json
import re
import subprocess
import sys
import tempfile
import tokenize
from pathlib import Path

# Placeholder markers. Comments accept the conventional bare "# TODO" form; strings need the
# marker form "TODO:" / "TODO(" so a to-do app's "TODO" status value is not reported.
_PHRASES = (
    r"(?i:\bimplement (?:this|me|here|later)\b|\bnot (?:yet )?implemented\b"
    r"|\byour (?:code|logic|implementation) here\b|(?<!:)\bplaceholder\b(?!\s*=)|\blorem ipsum\b)"
)
COMMENT_MARKER = re.compile(r"\b(?:TODO|FIXME|XXX)\b\s*(?:[:(\-]|$)|" + _PHRASES)
STRING_MARKER = re.compile(r"\b(?:TODO|FIXME)\b\s*[:(]|" + _PHRASES)
ROUTE_METHODS = {"get", "post", "put", "patch", "delete"}
# Parameters FastAPI injects from the framework rather than from the caller's request.
INJECTED_TYPES = {"Request", "Response", "BackgroundTasks", "WebSocket", "HTTPConnection"}


def _name(node):
    """Bare name of a Name/Attribute/Call target: `abc.abstractmethod` -> abstractmethod."""
    target = node.func if isinstance(node, ast.Call) else node
    return target.id if isinstance(target, ast.Name) else getattr(target, "attr", "")


def _raises_not_implemented(node):
    return isinstance(node, ast.Raise) and node.exc is not None and _name(node.exc) == "NotImplementedError"


def _is_ellipsis(node):
    return isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and node.value.value is Ellipsis


def _route_inputs(fn):
    """Caller-supplied parameters of an @<app>.<method>("/path") handler; None for other functions."""
    if not any(
        isinstance(d, ast.Call)
        and isinstance(d.func, ast.Attribute)
        and d.func.attr in ROUTE_METHODS
        and d.args
        and isinstance(d.args[0], ast.Constant)
        and isinstance(d.args[0].value, str)
        for d in fn.decorator_list
    ):
        return None
    args = fn.args
    positional = args.posonlyargs + args.args
    defaults = dict(zip([a.arg for a in positional][::-1], args.defaults[::-1]))
    defaults.update({a.arg: d for a, d in zip(args.kwonlyargs, args.kw_defaults) if d is not None})
    inputs = []
    for arg in positional + args.kwonlyargs + [a for a in (args.vararg, args.kwarg) if a]:
        annotation = ast.unparse(arg.annotation).split("[")[0].split(".")[-1] if arg.annotation else ""
        default = defaults.get(arg.arg)
        if (
            arg.arg in {"self", "cls"}
            or arg.arg.startswith("_")
            or annotation in INJECTED_TYPES
            or (isinstance(default, ast.Call) and _name(default) == "Depends")
        ):
            continue
        inputs.append(arg.arg)
    return inputs


def _is_literal(node):
    try:
        ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return False
    return True


def placeholder_findings(tree, source):
    """(line, description) for placeholder, stubbed or input-independent generated code.

    Deterministic and static: nothing is executed. Reported:
    - a function whose body (after its docstring) is only pass, ``...`` or raise NotImplementedError;
    - any other ``raise NotImplementedError`` or bare ``...`` statement inside a function;
    - TODO/FIXME/XXX comments, and "placeholder", "implement this", "not implemented",
      "your code here" or "lorem ipsum" in comments or string literals (dict keys excluded);
    - an HTTP route handler that takes caller input but never reads it and only returns
      constant literals, so its response cannot depend on the request.
    Exempt: @abstractmethod/@overload functions and methods of Protocol classes (including their
    docstrings and comments); route handlers
    without caller input (GET /health returning {"status": "ok"} is legitimate); parameters FastAPI
    injects (Request, Response, BackgroundTasks, WebSocket, Depends(...)) or named with a leading
    underscore; `pass` inside a block that has other statements (for example `except KeyError: pass`).
    Limits: a heuristic, not a proof of correctness. A handler that reads its input but computes
    the wrong answer, ignores its input while returning a non-literal (Response(status_code=204)),
    or marks a stub with an unusual phrase is not detected; the approved acceptance examples and
    isolated runtime validation cover behaviour.
    """
    findings, reported = [], set()

    def report(node, description):
        if id(node) not in reported:
            reported.add(id(node))
            findings.append((node.lineno, description))

    exempt, exempt_lines = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and any(_name(base) == "Protocol" for base in node.bases):
            exempt |= {id(item) for item in node.body}
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if id(fn) in exempt or any(_name(d) in {"abstractmethod", "overload"} for d in fn.decorator_list):
            # An interface declaration, including its docstring ("subclasses implement this").
            exempt_lines.update(range(fn.lineno, fn.end_lineno + 1))
            continue
        body = fn.body[1:] if ast.get_docstring(fn) is not None else fn.body
        if body and all(isinstance(s, ast.Pass) or _is_ellipsis(s) or _raises_not_implemented(s) for s in body):
            reported.update(id(statement) for statement in body)
            report(fn, f"{fn.name} has no implementation: its body is only pass, ... or raise NotImplementedError")
        for node in ast.walk(fn):
            if _raises_not_implemented(node):
                report(node, f"{fn.name} raises NotImplementedError: the behaviour is not implemented")
            elif _is_ellipsis(node):
                report(node, f"{fn.name} contains a bare ... placeholder statement")
        inputs = _route_inputs(fn)
        if inputs:
            used = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
            returns = [n for n in ast.walk(fn) if isinstance(n, ast.Return)]
            if not used & set(inputs) and returns and all(r.value is None or _is_literal(r.value) for r in returns):
                report(
                    fn,
                    f"route handler {fn.name} returns a hardcoded constant and never uses its inputs "
                    f"({', '.join(inputs)}), so the response cannot depend on the request",
                )
    keys = {id(k) for n in ast.walk(tree) if isinstance(n, ast.Dict) for k in n.keys if k is not None}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in keys
            and node.lineno not in exempt_lines
            and (match := STRING_MARKER.search(node.value))
        ):
            report(node, f"string literal contains the placeholder marker {match.group(0).strip()!r}")
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if (
                token.type == tokenize.COMMENT
                and token.start[0] not in exempt_lines
                and (match := COMMENT_MARKER.search(token.string))
            ):
                findings.append((token.start[0], f"comment contains the placeholder marker {match.group(0).strip()!r}"))
    except (tokenize.TokenError, SyntaxError):
        pass  # The source already parsed; a tokenizer edge case must not hide the AST findings.
    return sorted(findings)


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
    for line, description in placeholder_findings(tree, source):
        issue(
            line,
            "placeholder",
            "error",
            description,
            "Replace the placeholder with the complete implementation the approved scope requires",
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
