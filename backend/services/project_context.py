"""Local lexical RAG over bounded, versioned source; no model or code execution."""

import ast
import re
from backend.core.config import ROOT
from backend.core.security import content_hash


def retrieve_source(files, question, limit=6):
    terms = set(re.findall(r"[a-z_][a-z_0-9]+", question.lower()))
    terms -= {
        "what",
        "does",
        "the",
        "this",
        "that",
        "how",
        "and",
        "for",
        "with",
        "can",
        "you",
        "explain",
        "please",
        "cite",
    }
    chunks = []
    for path, source in sorted(files.items()):
        lines = source.splitlines()
        for start in range(0, len(lines), 55):
            text = "\n".join(lines[start : start + 65])[:6500]
            words = set(re.findall(r"[a-z_][a-z_0-9]+", (path + " " + text).lower()))
            definitions = set(re.findall(r"(?:def|class)\s+([a-zA-Z_][a-zA-Z_0-9]*)", text))
            score = len(terms & words) + 12 * len(terms & definitions) + (2 if path.endswith(".py") else 0)
            chunks.append((score, {"id": f"{path}:{start + 1}", "path": path, "line": start + 1, "excerpt": text}))
    return [chunk for _, chunk in sorted(chunks, key=lambda pair: (-pair[0], pair[1]["id"]))[:limit]]


def starter_files(template):
    from backend.services.generator_service import TEMPLATES

    if template not in TEMPLATES:
        raise ValueError("Unsupported template")
    directory = ROOT / "templates" / TEMPLATES[template]
    allowed = {
        "app/__init__.py",
        "app/main.py",
        "tests/test_main.py",
        "requirements.txt",
        "requirements.lock",
        "Dockerfile",
        ".dockerignore",
        "README.md",
        "pyproject.toml",
    }
    if template == "fastapi-web":
        allowed |= {"web/index.html", "web/assets/app.js", "web/assets/style.css"}
    return {path: (directory / path).read_text() for path in sorted(allowed)}


def routes(files):
    found = set()
    for path, source in files.items():
        if not path.endswith(".py") or not path.startswith("app/"):
            continue
        for node in ast.walk(ast.parse(source)):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "app"
                and node.func.attr == "mount"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value in {"/metrics", "/assets"}
            ):
                found.add("GET " + node.args[0].value)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "app"
                and node.func.attr in {"get", "post", "put", "patch", "delete", "options", "head"}
            ):
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    found.add(node.func.attr.upper() + " " + node.args[0].value)
    return sorted(found)


def scoped_context(files, question):
    return {
        "content_hash": content_hash(files),
        "retrieval": "local lexical source retrieval",
        "references": retrieve_source(files, question),
        "source_facts": explain_symbols(files, question),
    }


def inference_context(context):
    """Avoid sending duplicated full-source evidence to small local models."""
    return {
        "content_hash": context["content_hash"],
        "retrieval": context["retrieval"],
        "references": [{**ref, "excerpt": ref["excerpt"][:900]} for ref in context["references"][:2]],
    }


def explain_symbols(files, question):
    """Parser-derived facts keep local code guidance useful when model prose is weak."""
    terms = set(re.findall(r"[a-z_][a-z_0-9]+", question.lower()))
    matches, fallback = [], []
    for path, source in files.items():
        if not path.startswith("app/") or not path.endswith(".py"):
            continue
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            endpoints = []
            for dec in node.decorator_list:
                if (
                    isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Attribute)
                    and dec.func.attr in {"get", "post", "put", "patch", "delete"}
                    and dec.args
                    and isinstance(dec.args[0], ast.Constant)
                ):
                    endpoints.append(dec.func.attr.upper() + " " + str(dec.args[0].value))
            body_nodes, pending = [], list(node.body)
            while pending:
                child = pending.pop()
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    continue
                body_nodes.append(child)
                pending.extend(ast.iter_child_nodes(child))
            calls = list(dict.fromkeys(ast.unparse(n.func)[:80] for n in body_nodes if isinstance(n, ast.Call)))[:8]
            returned = [ast.unparse(n.value)[:140] for n in body_nodes if isinstance(n, ast.Return) and n.value][:3]
            text = f"{node.name}({ast.unparse(node.args)}) — {path}:{node.lineno}. "
            if endpoints:
                text += "Handles " + ", ".join(endpoints) + ". "
            if ast.get_docstring(node):
                text += "Docstring: " + ast.get_docstring(node)[:300] + " "
            if calls:
                text += "Calls: " + ", ".join(calls) + ". "
            if returned:
                text += "Returns: " + "; ".join(returned) + "."
            (matches if node.name.lower() in terms else fallback).append(text)
    return (matches or fallback)[:4]
