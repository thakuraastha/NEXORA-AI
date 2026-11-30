"""Functional self-test: NEXORA's own business logic on known inputs with known correct outputs.

HTTP 200 from /health proves only that the process answers. This proves the analysis, retrieval,
diagnosis and persistence paths produce the right results. No model call and no external network:
it runs every few minutes (watchdog, Blackbox probe) and after every deployment.
"""
import time

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


@case
def static_analysis():
    from backend.services.ast_service import analyze

    result = analyze("import os\nx = eval(input())\n", tools=False)
    flagged = any("eval" in issue.get("description", "") for issue in result["issues"])
    clean = analyze("def add(a, b):\n    return a + b\n", tools=False)
    return flagged and not result["valid"] and clean["valid"], {"eval_flagged": flagged, "clean_code_valid": clean["valid"]}


@case
def runbook_retrieval():
    from rag.retriever import retrieve

    docs = retrieve("ModuleNotFoundError: No module named requests pod CrashLoopBackOff")
    sources = [d.metadata.get("source", "") for d in docs]
    relevant = any(s.startswith(("python_errors.md", "kubernetes_errors.md", "docker_errors.md")) for s in sources)
    return relevant, {"sources": sources[:4]}


@case
def deterministic_diagnosis():
    from backend.services.rag_service import deterministic_diagnosis

    result = deterministic_diagnosis("Last State: Terminated\nReason: OOMKilled\nExit Code: 137")
    ok = result["confidence"] == "confirmed" and "memory" in result["summary"].lower()
    return ok, {"summary": result["summary"], "confidence": result["confidence"]}


@case
def database():
    from sqlalchemy import text

    from backend.core.database import SessionLocal
    from backend.core.migrations import HEAD

    with SessionLocal() as db:
        version = db.execute(text("SELECT version_num FROM alembic_version")).scalar()
        db.execute(text("SELECT 1")).scalar()
    return version == HEAD, {"schema": version}


def selftest():
    checks = []
    for fn in CASES:
        started = time.monotonic()
        try:
            passed, detail = fn()
        except Exception as exc:
            passed, detail = False, {"error": type(exc).__name__}
        checks.append({"name": fn.__name__, "passed": bool(passed), "ms": round((time.monotonic() - started) * 1000),
                       "detail": detail})
    return {"passed": all(c["passed"] for c in checks), "checks": checks}
