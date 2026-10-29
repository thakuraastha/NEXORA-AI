#!/usr/bin/env python3
"""Fail CI on syntax errors and dangerous dynamic execution, without importing source."""

import ast
from pathlib import Path
import sys

root = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
failures = []
for path in root.rglob("*.py"):
    if any(p.startswith(".") or p in {"__pycache__", "templates"} for p in path.relative_to(root).parts):
        continue
    try:
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec"}:
                failures.append(f"{path}:{node.lineno}: forbidden {node.func.id}()")
    except SyntaxError as exc:
        failures.append(f"{path}:{exc.lineno}: {exc.msg}")
print("\n".join(failures) if failures else "AST checks passed")
sys.exit(bool(failures))
