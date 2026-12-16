"""Every static generation finding of one exact source version, persisted and used as an approval gate.

A finding is ``{stage, severity, rule, file, line, message}``. Stages:

- static: Python syntax and file-map checks, ruff (E4/E7/E9/F);
- modules: imports outside the dependency contract and execution primitives;
- routing: literal ``@app.<method>`` decorators in app/main.py and the approved route set;
- contract: the approved acceptance examples, compared statically with app/main.py;
- scaffold: GET /health and the /metrics mount;
- web: local, connected browser assets;
- javascript: ``node --check`` of every .js file (an error when node is missing: never a silent pass);
- wiring: UI request targets against the generated FastAPI routes (backend/services/wiring_check.py);
- ast / security: ast_service.analyze (docstrings, length, placeholders, risky calls, bandit).

Findings are stored as an ``ArtifactCheck`` row of kind ``generation_findings`` bound to the project and its
content hash (no new table). They are "unresolved" while the source has that hash: changing the source is
the only way to resolve one, and a new hash gets its own findings. Approval refuses a hash with error findings.
"""

import json
import uuid

from sqlalchemy import select

from backend.core.security import content_hash

KIND = "generation_findings"
# Errors that a new model attempt cannot fix: the environment, not the source, must change.
ENVIRONMENT_RULES = {"node-missing", "tool-unavailable"}


def finding(stage, severity, message, file=None, line=None, rule=""):
    return {"stage": stage, "severity": severity, "rule": rule or stage, "file": file, "line": line,
            "message": str(message)[:600]}


def _from_report(path, report):
    """ast_service.analyze report -> findings (ruff/bandit/risky calls are kept, a tool that did not run is an error)."""
    stages = {"syntax": "static", "ruff": "static", "bandit": "security", "risky-call": "security",
              "contract": "contract"}
    items = [finding(stages.get(issue.get("category"), "ast"), issue.get("severity", "warning"),
                     issue.get("description", ""), issue.get("file") or path, issue.get("line"),
                     issue.get("category", "")) for issue in report.get("issues", [])]
    if report.get("tools") is not None and not any(item["rule"] == "syntax" for item in items):
        for tool in ["ruff", "bandit"]:
            if report["tools"].get(tool, {}).get("status") != "completed":
                items.append(finding("security" if tool == "bandit" else "static", "error",
                                     f"{tool} did not complete for {path}; static security checks must run before "
                                     "approval", path, None, "tool-unavailable"))
    return items


def collect(files, scope=None, *, reports=None, contract_problems=None):
    """All findings for a file map. Nothing is executed (node --check only parses)."""
    from backend.services import generator_service as g
    from backend.services.web_contract import validate_web
    from backend.services.wiring_check import findings as wiring

    items = []

    def guarded(stage, check, path=None):
        try:
            message = check()
        except (ValueError, SyntaxError) as exc:
            message = str(exc)
        if message:
            items.append(finding(stage, "error", message, path))
            return False
        return True

    python_ok = True
    for path, source in files.items():
        if path.endswith(".py"):
            try:
                compile(source, path, "exec", dont_inherit=True)
            except SyntaxError:
                python_ok = False  # analyze() reports the syntax error with its line
    if reports is None:
        from backend.services.ast_service import analyze

        reports = {path: analyze(source, path) for path, source in files.items() if path.endswith(".py")}
    if not reports:
        items.append(finding("static", "error", "The project has no Python source to review"))
    for path, report in reports.items():
        items += _from_report(path, report)
    for path, source in files.items():
        if path.endswith(".js"):
            try:
                g.check_javascript(path, source)
            except g.JavaScriptNotChecked:
                items.append(finding("javascript", "error", g.NODE_MISSING, path, None, "node-missing"))
            except ValueError as exc:
                items.append(finding("javascript", "error", exc, path, None, "syntax"))
    if python_ok and "app/main.py" in files:
        guarded("modules", lambda: g.validate_generated_modules(files))
        guarded("routing", lambda: g.validate_routing_contract(files), "app/main.py")
        if scope:
            guarded("routing", lambda: g.route_set_problem(files, scope, "web/index.html" in files), "app/main.py")
        guarded("scaffold", lambda: g.scaffold_problem(files), "app/main.py")
        if contract_problems is None:
            contract_problems = []
            for check in (g.validate_framework_usage, lambda f: g.validate_acceptance_contract(f, scope)):
                try:
                    check(files)
                except (ValueError, SyntaxError) as exc:
                    contract_problems.append(str(exc))
        reported = {item["message"] for item in items if item["stage"] == "contract"}
        for problem in contract_problems:
            if problem[:500] not in reported and problem not in reported:
                items.append(finding("contract", "error", problem, "app/main.py", None, "contract"))
        items += wiring(files)
    elif "app/main.py" not in files:
        items.append(finding("scaffold", "error", "app/main.py is missing"))
    guarded("web", lambda: validate_web(files), "web/index.html")
    return items


def errors(findings):
    return [item for item in findings if item["severity"] == "error"]


def repairable(findings):
    return [item for item in errors(findings) if item["rule"] not in ENVIRONMENT_RULES]


def counts(findings):
    return {level: sum(item["severity"] == level for item in findings) for level in ["error", "warning", "info"]}


def summary(findings, limit=3):
    """One line naming what blocks review, e.g. for a job message."""
    blocking = errors(findings)
    head = "; ".join(f"{item['stage']}: {item['message'][:160]}" for item in blocking[:limit])
    more = f" (+{len(blocking) - limit} more)" if len(blocking) > limit else ""
    return f"{len(blocking)} error finding(s) block approval: {head}{more}"


def record(db, project, findings, origin):
    """Persist the findings of the project's current source (flushed; commits with the caller)."""
    from backend.models.tables import ArtifactCheck

    version = content_hash(project.files)
    row = ArtifactCheck(id=uuid.uuid4().hex, project_id=project.id, content_hash=version, kind=KIND,
                        result={"content_hash": version, "origin": origin, "findings": findings,
                                "counts": counts(findings), "blocking": len(errors(findings))})
    db.add(row)
    db.flush()
    return row


def scope_of(project):
    """The approved scope written into the generated project (NEXORA_SCOPE.json), or None."""
    try:
        return json.loads(project.files.get("NEXORA_SCOPE.json", "")).get("approved_scope")
    except (ValueError, AttributeError):
        return None


def stored(db, project):
    """Newest persisted findings for the current hash, or None. Rows whose analysis tools did not run are
    ignored, so a recovered tool is re-run without a source change."""
    from backend.models.tables import ArtifactCheck

    version = content_hash(project.files)
    for row in db.scalars(select(ArtifactCheck).where(ArtifactCheck.project_id == project.id,
                                                      ArtifactCheck.content_hash == version,
                                                      ArtifactCheck.kind == KIND)
                          .order_by(ArtifactCheck.created_at.desc())):
        if not any(item.get("rule") == "tool-unavailable" for item in row.result.get("findings", [])):
            return row
        return None
    return None


def current(db, project, reports=None, origin="review"):
    """The findings of the project's current source: persisted ones, else computed now and persisted."""
    row = stored(db, project)
    if row is None:
        row = record(db, project, collect(dict(project.files), scope_of(project), reports=reports), origin)
    return row


def view(row):
    return {"id": row.id, "created_at": row.created_at, **row.result}
