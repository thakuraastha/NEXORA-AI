"""Parser-derived file outlines, so "understand this code" works even without a model.

Python is parsed with ``ast`` (never imported or executed). Other languages get a
line-based scan for common definition keywords; that is a hint, not a parse.
"""

import ast
import re

DEFINITION = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:public\s+|private\s+|protected\s+|static\s+)*"
    r"(?:async\s+)?(?P<kind>function|class|interface|func|fn|def|struct|enum|type)\s+(?P<name>[A-Za-z_]\w*)"
)
ARROW = re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+(?P<name>[A-Za-z_]\w*)\s*=\s*(?:async\s*)?\(")
ROUTE_METHODS = {"get", "post", "put", "patch", "delete", "route", "api_route", "websocket"}


def _first_line(text):
    return (text or "").strip().splitlines()[0][:200] if (text or "").strip() else ""


def _function(node, owner=None):
    endpoints = []
    for decorator in node.decorator_list:
        if (
            isinstance(decorator, ast.Call)
            and isinstance(decorator.func, ast.Attribute)
            and decorator.func.attr in ROUTE_METHODS
            and decorator.args
            and isinstance(decorator.args[0], ast.Constant)
        ):
            endpoints.append(decorator.func.attr.upper() + " " + (str(decorator.args[0].value) or "/"))
    calls = []
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            name = ast.unparse(child.func)[:60]
            if name not in calls:
                calls.append(name)
    return {
        "kind": "method" if owner else "function",
        "name": (owner + "." if owner else "") + node.name,
        "line": node.lineno,
        "end_line": getattr(node, "end_lineno", node.lineno),
        "signature": f"{'async ' if isinstance(node, ast.AsyncFunctionDef) else ''}def {node.name}({ast.unparse(node.args)})"
        + (f" -> {ast.unparse(node.returns)}" if node.returns else ""),
        "doc": _first_line(ast.get_docstring(node)),
        "endpoints": endpoints,
        "calls": calls[:10],
    }


def python_outline(source):
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return {"parsed": False, "error": f"Syntax error at line {exc.lineno}: {exc.msg}", "symbols": [], "imports": []}
    imports, symbols = [], []
    for node in tree.body:
        if isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imports.append(("." * node.level) + (node.module or ""))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols.append(_function(node))
        elif isinstance(node, ast.ClassDef):
            symbols.append(
                {
                    "kind": "class",
                    "name": node.name,
                    "line": node.lineno,
                    "end_line": getattr(node, "end_lineno", node.lineno),
                    "signature": f"class {node.name}"
                    + (f"({', '.join(ast.unparse(b) for b in node.bases)})" if node.bases else ""),
                    "doc": _first_line(ast.get_docstring(node)),
                    "endpoints": [],
                    "calls": [],
                }
            )
            symbols.extend(
                _function(child, node.name)
                for child in node.body
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            )
    return {
        "parsed": True,
        "doc": _first_line(ast.get_docstring(tree)),
        "imports": list(dict.fromkeys(imports))[:40],
        "symbols": symbols[:200],
    }


def generic_outline(source):
    symbols = []
    for number, line in enumerate(source.splitlines(), 1):
        match = DEFINITION.match(line) or ARROW.match(line)
        if match:
            kind = match.groupdict().get("kind") or "function"
            symbols.append(
                {
                    "kind": kind,
                    "name": match["name"],
                    "line": number,
                    "end_line": number,
                    "signature": line.strip()[:160],
                }
            )
    return {
        "parsed": False,
        "note": "Definitions detected by keyword scan, not a full parse.",
        "symbols": symbols[:200],
    }


def outline(path, source):
    lines = source.splitlines()
    result = python_outline(source) if path.endswith(".py") else generic_outline(source)
    return {
        "path": path,
        "language": path.rsplit(".", 1)[-1] if "." in path else "text",
        "lines": len(lines),
        "blank_lines": sum(1 for line in lines if not line.strip()),
        **result,
    }
