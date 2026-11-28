"""Python symbol graph with lexical resolution and explicit uncertainty."""

import ast
import hashlib
import time
import re
from functools import lru_cache
from collections import defaultdict

VERSION = "python-graph-3"
# Review classes. Removal still requires a human "confirmed_unused" review for every class.
CLASSIFICATIONS = {
    "high": "confirmed_unused_candidate",
    "medium": "potentially_unused",
    "low": "dynamic_or_uncertain",
}


def classify(confidence):
    return CLASSIFICATIONS.get(confidence, "dynamic_or_uncertain")
EXECUTABLE = {"CALLS", "REFERENCES", "REGISTERS_CALLBACK"}


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def source_lines(source, keepends=False):
    # AST line numbers use physical CR/LF lines, not Unicode separators inside strings.
    lines = [line for line in re.findall(r"[^\r\n]*(?:\r\n|\r|\n|$)", source) if line]
    return lines if keepends else [line.rstrip("\r\n") for line in lines]


def module_name(path):
    parts = path.removesuffix(".py").split("/")
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def expression(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = expression(node.value)
        return base + "." + node.attr if base else ""
    return ""


@lru_cache(maxsize=128)
def parse_file(path, source, version=VERSION):
    tree = ast.parse(source, filename=path)
    symbols = []
    facts = []
    imports = []
    limitations = []
    bindings = defaultdict(set)
    module = module_name(path)
    module_id = path + "::<module>"
    symbols.append(
        {
            "id": module_id,
            "identity": module_id,
            "name": module,
            "qualified_name": module,
            "kind": "module",
            "language": "python",
            "file": path,
            "scope": "",
            "start_line": 1,
            "end_line": len(source_lines(source)),
            "start_column": 0,
            "end_column": 0,
            "visibility": "module",
            "decorators": [],
            "fingerprint": digest(source),
            "roots": ["module initialization may execute"],
            "limitations": [],
        }
    )
    scopes = [module_id]
    names = []
    kinds = []
    counts = defaultdict(int)

    class Walker(ast.NodeVisitor):
        def define(self, node, kind):
            parent = scopes[-1]
            key = path + "::" + ".".join(names + [node.name])
            counts[key] += 1
            identity = key + ("#" + str(counts[key]) if counts[key] > 1 else "")
            decorators = [ast.unparse(d) for d in getattr(node, "decorator_list", [])]
            roots = []
            uncertain = []
            if kind in {"function", "method"}:
                if node.name.startswith("test_"):
                    roots.append("test function")
                for decorator in decorators:
                    if any(
                        part in decorator.split("(")[0].split(".")
                        for part in [
                            "get",
                            "post",
                            "put",
                            "patch",
                            "delete",
                            "route",
                            "websocket",
                            "middleware",
                            "exception_handler",
                            "head",
                            "options",
                            "command",
                            "callback",
                            "on_event",
                            "fixture",
                            "contextmanager",
                            "asynccontextmanager",
                        ]
                    ):
                        roots.append("framework/decorator entry point")
                    else:
                        uncertain.append("Decorator semantics are not fully resolved")
                if node.name.startswith("__") and node.name.endswith("__"):
                    roots.append("Python/framework lifecycle convention")
            if kinds and kinds[-1] == "class" and kind != "class":
                uncertain.append("Method use through runtime objects or external consumers may be invisible")
            if counts[key] > 1:
                uncertain.append("Repeated definition in the same lexical scope")
            start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
            symbols.append(
                {
                    "id": identity,
                    "identity": identity,
                    "name": node.name,
                    "qualified_name": module + "." + ".".join(names + [node.name]),
                    "kind": kind,
                    "language": "python",
                    "file": path,
                    "scope": parent,
                    "start_line": start,
                    "end_line": node.end_lineno,
                    "start_column": node.col_offset,
                    "end_column": node.end_col_offset,
                    "visibility": "private" if node.name.startswith("_") else "public",
                    "decorators": decorators,
                    "fingerprint": digest("\n".join(source_lines(source)[start - 1 : node.end_lineno])),
                    "body_fingerprint": digest(
                        ast.dump(ast.Module(body=node.body, type_ignores=[]), include_attributes=False)
                    ),
                    "roots": roots,
                    "limitations": uncertain,
                }
            )
            facts.append({"source": parent, "type": "HAS_MEMBER", "target_id": identity, "line": node.lineno})
            for d in getattr(node, "decorator_list", []):
                self.visit(d)
            if kind == "class":
                facts.append(
                    {
                        "source": parent,
                        "type": "REFERENCES",
                        "target_id": identity,
                        "line": node.lineno,
                        "reason": "class definition evaluates its body",
                    }
                )
                for base in node.bases:
                    facts.append(
                        {"source": identity, "type": "INHERITS_FROM", "name": expression(base), "line": base.lineno}
                    )
            else:
                for argument in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]:
                    if argument.annotation:
                        self.visit(argument.annotation)
                if node.returns:
                    self.visit(node.returns)
                for default in [*node.args.defaults, *[v for v in node.args.kw_defaults if v]]:
                    self.visit(default)
            if kind in {"function", "method"}:
                bindings[identity].update(
                    arg.arg for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
                )
                bindings[identity].update(arg.arg for arg in [node.args.vararg, node.args.kwarg] if arg)
            scopes.append(identity)
            names.append(node.name)
            kinds.append("class" if kind == "class" else "function")
            for child in node.body:
                self.visit(child)
            scopes.pop()
            names.pop()
            kinds.pop()

        def visit_FunctionDef(self, node):
            self.define(node, "method" if kinds and kinds[-1] == "class" else "function")

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_ClassDef(self, node):
            self.define(node, "class")

        def visit_Assign(self, node):
            if any(isinstance(target, ast.Name) and target.id == "__all__" for target in node.targets) and isinstance(
                node.value, (ast.List, ast.Tuple)
            ):
                for value in node.value.elts:
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        facts.append(
                            {"source": scopes[-1], "type": "EXPORTS", "name": value.value, "line": value.lineno}
                        )
            self.generic_visit(node)

        def visit_Import(self, node):
            for alias in node.names:
                imports.append(
                    {
                        "scope": scopes[-1],
                        "alias": alias.asname or alias.name.split(".")[0],
                        "target": alias.name if alias.asname else alias.name.split(".")[0],
                        "line": node.lineno,
                    }
                )

        def visit_ImportFrom(self, node):
            package = module.split(".") if path.endswith("/__init__.py") else module.split(".")[:-1]
            base = (
                ".".join(package[: len(package) - node.level + 1] + ([node.module] if node.module else []))
                if node.level
                else (node.module or "")
            )
            for alias in node.names:
                if alias.name == "*":
                    limitations.append("Wildcard import prevents complete name resolution")
                imports.append(
                    {
                        "scope": scopes[-1],
                        "alias": alias.asname or alias.name,
                        "target": base + "." + alias.name,
                        "line": node.lineno,
                    }
                )

        def visit_Call(self, node):
            name = expression(node.func)
            facts.append(
                {"source": scopes[-1], "type": "CALLS", "name": name, "line": node.lineno, "reason": "call expression"}
            )
            if (
                name.split(".")[-1]
                in {
                    "eval",
                    "exec",
                    "getattr",
                    "setattr",
                    "globals",
                    "locals",
                    "get_type_hints",
                    "import_module",
                    "__import__",
                }
                or not name
            ):
                limitations.append("Dynamic call/reflection can hide references")
            self.visit(node.func)
            for arg in [*node.args, *[k.value for k in node.keywords]]:
                if isinstance(arg, (ast.Name, ast.Attribute)):
                    facts.append(
                        {
                            "source": scopes[-1],
                            "type": "REGISTERS_CALLBACK",
                            "name": expression(arg),
                            "line": arg.lineno,
                            "reason": "function value passed to a call; registration semantics may vary",
                        }
                    )
                self.visit(arg)

        def visit_Name(self, node):
            if isinstance(node.ctx, ast.Store):
                bindings[scopes[-1]].add(node.id)
            if isinstance(node.ctx, ast.Load):
                facts.append(
                    {
                        "source": scopes[-1],
                        "type": "REFERENCES",
                        "name": node.id,
                        "line": node.lineno,
                        "reason": "loaded identifier",
                    }
                )

        def visit_Attribute(self, node):
            if isinstance(node.ctx, ast.Load):
                facts.append(
                    {
                        "source": scopes[-1],
                        "type": "REFERENCES",
                        "name": expression(node),
                        "line": node.lineno,
                        "reason": "loaded member",
                    }
                )

            if not isinstance(node.value, ast.Name):
                self.visit(node.value)

        def visit_Global(self, node):
            limitations.append("Dynamic global/nonlocal rebinding limits resolution")

        visit_Nonlocal = visit_Global

        def visit_Constant(self, node):
            # String references are uncertain, never silently resolved as calls.
            if isinstance(node.value, str) and node.value.isidentifier():
                facts.append(
                    {"source": scopes[-1], "type": "STRING_REFERENCE", "name": node.value, "line": node.lineno}
                )

    Walker().visit(tree)
    return {
        "symbols": symbols,
        "facts": facts,
        "imports": imports,
        "limitations": sorted(set(limitations)),
        "bindings": {key: sorted(value) for key, value in bindings.items()},
    }


def analyze_sources(files, entry_points=(), public_api=True, include_tests=False, progress=None):
    began = time.monotonic()
    parsed = {}
    failed = {}
    cache_hits = 0
    before = parse_file.cache_info().hits
    for index, (path, source) in enumerate(sorted(files.items())):
        if progress:
            progress(index, len(files), path)
        try:
            parsed[path] = parse_file(path, source)
        except (SyntaxError, ValueError, RecursionError) as exc:
            failed[path] = f"{type(exc).__name__}: file excluded from unused-code conclusions"
    parse_seconds = time.monotonic() - began
    cache_hits = parse_file.cache_info().hits - before
    graph_start = time.monotonic()
    nodes = {n["id"]: dict(n) for data in parsed.values() for n in data["symbols"]}
    if len(nodes) > 30000 or sum(len(data["facts"]) for data in parsed.values()) > 200000:
        raise ValueError("Source graph exceeds analysis limits; select a smaller directory")
    by_name = defaultdict(set)
    for node in nodes.values():
        by_name[node["name"]].add(node["id"])
    bindings = {key: set(value) for data in parsed.values() for key, value in data["bindings"].items()}
    by_qualified = defaultdict(list)
    scoped = defaultdict(list)
    import_aliases = {}
    for node in nodes.values():
        by_qualified[node["qualified_name"]].append(node["id"])
        if node["kind"] != "module":
            scoped[(node["scope"], node["name"])].append(node["id"])
    for path, data in parsed.items():
        for imp in data["imports"]:
            import_aliases[(imp["scope"], imp["alias"])] = imp["target"]
    edges = []
    unresolved = []
    uncertain_targets = set()
    seen = set()

    def ancestors(identifier):
        while identifier:
            yield identifier
            identifier = nodes[identifier].get("scope")

    def resolve(source, name):
        if not name:
            return []
        parts = name.split(".")
        if parts[0] in {"self", "cls"}:
            for scope in ancestors(source):
                if nodes[scope]["kind"] == "class":
                    return scoped.get((scope, ".".join(parts[1:])), [])
            return []
        for scope in ancestors(source):
            if nodes[scope]["kind"] == "class" and scope != source:
                continue
            if parts[0] in bindings.get(scope, set()):
                return []
            alias = import_aliases.get((scope, parts[0]))
            if alias:
                return by_qualified.get(alias + ("." + ".".join(parts[1:]) if len(parts) > 1 else ""), [])
            local = scoped.get((scope, parts[0]), [])
            if local:
                if len(parts) == 1:
                    return local
                candidates = local
                for part in parts[1:]:
                    candidates = [n for parent in candidates for n in scoped.get((parent, part), [])]
                return candidates
        return []

    for path, data in parsed.items():
        for imp in data["imports"]:
            targets = by_qualified.get(imp["target"], [])
            for target in targets:
                edges.append(
                    {
                        "source": imp["scope"],
                        "target": target,
                        "type": "IMPORTS",
                        "line": imp["line"],
                        "certainty": "confirmed",
                    }
                )
        for fact in data["facts"]:
            if fact["type"] == "STRING_REFERENCE":
                uncertain_targets.update(by_name.get(fact["name"], set()))
                continue
            targets = [fact["target_id"]] if "target_id" in fact else resolve(fact["source"], fact.get("name", ""))
            if len(targets) != 1:
                if fact["type"] in {"CALLS", "REGISTERS_CALLBACK", "INHERITS_FROM"}:
                    unresolved.append(
                        {
                            **fact,
                            "file": path,
                            "reason": "Ambiguous lexical target"
                            if targets
                            else "External, builtin, dynamic or unresolved target",
                            "candidates": targets,
                        }
                    )
                uncertain_targets.update(targets)
                # Unknown receiver member use may reference any same-named method; do not pick one.
                if "." in fact.get("name", ""):
                    uncertain_targets.update(
                        n["id"]
                        for n in (nodes[identifier] for identifier in by_name.get(fact["name"].split(".")[-1], set()))
                        if n["kind"] == "method"
                    )
                continue
            if fact["type"] == "EXPORTS":
                nodes[targets[0]]["roots"] = list(nodes[targets[0]]["roots"]) + ["explicit __all__ export"]
            edge = {k: v for k, v in fact.items() if k not in {"name", "target_id"}}
            edge.update(target=targets[0], certainty="confirmed")
            key = (edge["source"], edge["target"], edge["type"], edge["line"])
            if key not in seen:
                edges.append(edge)
                seen.add(key)
    roots = set()
    for node in nodes.values():
        reasons = list(node["roots"])
        if not include_tests:
            reasons = [r for r in reasons if r != "test function"]
        if node["qualified_name"] in entry_points or node["identity"] in entry_points:
            reasons.append("configured entry point")
        if public_api and node["visibility"] == "public" and node["kind"] in {"function", "method"}:
            reasons.append("potential public/external API")
        node["roots"] = reasons
        if reasons:
            roots.add(node["id"])
    adjacency = defaultdict(set)
    incoming = defaultdict(set)
    for edge in edges:
        if edge["type"] in EXECUTABLE:
            adjacency[edge["source"]].add(edge["target"])
            incoming[edge["target"]].add(edge["source"])
    reachable = set(roots)
    todo = list(roots)
    while todo:
        for target in adjacency[todo.pop()]:
            if target not in reachable:
                reachable.add(target)
                todo.append(target)
    # Mutual reachability identifies recursive groups without relying on call counts.
    index = 0
    indices = {}
    low = {}
    stack = []
    on_stack = set()
    groups = []

    def visit(v):
        nonlocal index
        indices[v] = low[v] = index
        index += 1
        stack.append(v)
        on_stack.add(v)
        for w in adjacency[v]:
            if w not in indices:
                visit(w)
                low[v] = min(low[v], low[w])
            elif w in on_stack:
                low[v] = min(low[v], indices[w])
        if low[v] == indices[v]:
            group = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                group.append(w)
                if w == v:
                    break
            if len(group) > 1 or v in adjacency[v]:
                groups.append(sorted(group))

    try:
        for v in list(nodes):
            if v not in indices:
                visit(v)
    except RecursionError:
        groups = []
    graph_seconds = time.monotonic() - graph_start
    analysis_start = time.monotonic()
    findings = []
    global_limitations = sorted({lim for data in parsed.values() for lim in data["limitations"]})
    if failed:
        global_limitations.append("Failed files may contain callers; scan is incomplete")
    for node in nodes.values():
        if node["kind"] not in {"function", "method"} or node["roots"]:
            continue
        evidence = []
        if not incoming[node["id"]]:
            evidence.append("No recognized incoming call or function-reference edge")
        if node["id"] not in reachable:
            evidence.append("Not reachable from the configured executable roots")
        if not evidence:
            continue
        limitations = list(node["limitations"]) + global_limitations
        if node["id"] in uncertain_targets:
            limitations.append("Uncertain member/string/ambiguous references may target this symbol")
        if node["visibility"] == "public":
            limitations.append("External consumers may use this public symbol")
        confidence = (
            "low"
            if failed
            or any("Dynamic" in limitation or "Wildcard" in limitation for limitation in global_limitations)
            or node["id"] in uncertain_targets
            or node["kind"] == "method"
            else "medium"
            if limitations or node["visibility"] == "public"
            else "high"
        )
        group = next((g for g in groups if node["id"] in g and not any(n in reachable for n in g)), [])
        findings.append(
            {
                "symbol": node,
                "category": "unreachable_group" if group else "unused_candidate",
                "explanation": "Potentially unused under this scan scope; human review is required.",
                "evidence": evidence,
                "callers": sorted(incoming[node["id"]]),
                "recursive_group": group,
                "confidence": confidence,
                "classification": classify(confidence),
                "confidence_reason": "Strong static scope evidence"
                if confidence == "high"
                else "Incomplete, dynamic, public or method resolution limits certainty",
                "limitations": sorted(set(limitations)),
            }
        )
    return {
        "analyzer_version": VERSION,
        "nodes": list(nodes.values()),
        "edges": edges,
        "unresolved": unresolved,
        "roots": sorted(roots),
        # Framework-managed and convention entry points are roots, never findings.
        "entry_points": sorted(
            node["id"]
            for node in nodes.values()
            if any("framework" in reason or "test function" in reason for reason in node["roots"])
        ),
        "findings": findings,
        "failed_files": failed,
        "parsed_files": sorted(parsed),
        "limitations": global_limitations,
        "timing": {
            "parse_seconds": parse_seconds,
            "graph_seconds": graph_seconds,
            "analysis_seconds": time.monotonic() - analysis_start,
            "total_seconds": time.monotonic() - began,
            "parse_cache_hits": cache_hits,
            "ai_seconds": 0,
        },
    }
