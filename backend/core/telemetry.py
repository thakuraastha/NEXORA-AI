"""Bounded labels and correlation IDs; request payloads and credentials are never logged."""

import contextvars
import hashlib
import json
import logging
import re
import time
import uuid
import threading
from contextlib import contextmanager
from prometheus_client import REGISTRY, Counter, Histogram, Gauge, generate_latest, CONTENT_TYPE_LATEST
from fastapi import Response

_trace_cleanup_lock = threading.Lock()
_last_trace_cleanup = 0.0

request_id = contextvars.ContextVar("request_id", default="")
# Caller-supplied correlation IDs are echoed into headers and logs, so only short, inert values are kept.
REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{8,128}")


def valid_request_id(value):
    return isinstance(value, str) and bool(REQUEST_ID_PATTERN.fullmatch(value))


def incoming_request_id(value):
    """The caller's X-Request-ID when it is safe to propagate, otherwise a new one."""
    return value if valid_request_id(value) else uuid.uuid4().hex


def traceparent(identifier=None):
    """W3C traceparent for a correlation ID; IDs that are not 32 hex digits map to a stable trace ID."""
    identifier = identifier or request_id.get() or uuid.uuid4().hex
    trace = identifier if re.fullmatch(r"[0-9a-f]{32}", identifier) else hashlib.sha256(identifier.encode()).hexdigest()[:32]
    return f"00-{trace}-{uuid.uuid4().hex[:16]}-01"
TARGETS = Gauge("nexora_latency_target_seconds", "Initial latency target", ["operation"])
REQUESTS = Counter("nexora_api_requests_total", "API responses", ["route", "method", "status"])
LATENCY = Histogram(
    "nexora_api_duration_seconds",
    "API duration",
    ["route", "method", "status"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 15, 60, 180),
)
MODEL_TIME = Histogram(
    "nexora_model_duration_seconds",
    "Model inference duration",
    ["model", "outcome"],
    buckets=(1, 5, 15, 30, 60, 120, 180, 300),
)
OUTCOMES = Counter("nexora_operation_results_total", "Operation results", ["operation", "outcome"])
RUNTIME_VALIDATIONS = Counter(
    "nexora_runtime_validation_total", "Isolated runtime validation results of generated projects", ["result", "stage"]
)
RUNTIME_RESULTS = ("passed", "failed", "unavailable")


def runtime_validation_stage(result):
    """How far an isolated validation got, read from the evidence fields artifact_validation adds as it goes:
    config (no pinned validator image; nothing ran), submit (no Job created: capacity limit or cluster API
    error), run (the Job started but gave no verdict: deadline or API error), tests (verdict from the tests
    and HTTP checks)."""
    if "job_name" not in result:
        return "config"
    if "job_uid" not in result:
        return "submit"
    return "tests" if "pods" in result else "run"


def record_runtime_validation(result):
    """Count one runtime validation result with bounded labels (unknown statuses become "other")."""
    status = result.get("status")
    RUNTIME_VALIDATIONS.labels(status if status in RUNTIME_RESULTS else "other", runtime_validation_stage(result)).inc()


class GenerationQueueCollector:
    """nexora_generation_queue_depth{status="queued"|"running"}, read from the job table at scrape time, so
    every replica reports the same global value (aggregate with max, not sum). If the database cannot be
    read no sample is exported, and the absence is visible rather than a misleading zero."""

    def __init__(self, sessions=None):
        self.sessions = sessions

    def describe(self):
        return []

    def collect(self):
        from prometheus_client.core import GaugeMetricFamily

        try:
            from backend.services.job_service import QUEUE_LIMIT, queue_depth

            if self.sessions is None:
                from backend.core.database import SessionLocal as sessions
            else:
                sessions = self.sessions
            with sessions() as db:
                depth = queue_depth(db)
        except Exception:
            log.debug("Generation queue depth unavailable")
            return
        family = GaugeMetricFamily(
            "nexora_generation_queue_depth",
            f"Generation jobs queued or running (a workspace at {QUEUE_LIMIT} gets 429)",
            labels=["status"],
        )
        for status, count in depth.items():
            family.add_metric([status], count)
        yield family


_queue_collector = None


def record_span(name, outcome, duration):
    global _last_trace_cleanup
    if not request_id.get():
        return
    try:
        from backend.core.database import SessionLocal
        from backend.models.tables import TraceSpan

        with SessionLocal() as db:
            db.add(
                TraceSpan(
                    trace_id=request_id.get(),
                    span_id=uuid.uuid4().hex[:16],
                    operation=name,
                    outcome=outcome,
                    duration_seconds=duration,
                )
            )
            from datetime import datetime, timezone, timedelta
            from sqlalchemy import delete

            with _trace_cleanup_lock:
                if time.monotonic() - _last_trace_cleanup >= 3600:
                    db.execute(delete(TraceSpan).where(TraceSpan.created_at < datetime.now(timezone.utc) - timedelta(days=7)))
                    _last_trace_cleanup = time.monotonic()
            db.commit()
    except Exception:
        log.debug("Trace storage unavailable")


OPERATIONS = Histogram(
    "nexora_operation_duration_seconds",
    "Operation duration",
    ["operation", "outcome"],
    buckets=(0.1, 0.5, 1, 5, 15, 30, 60, 120, 300),
)


class JsonFormatter(logging.Formatter):
    """One JSON object per line; messages and tracebacks pass through credential redaction."""

    def format(self, record):
        from datetime import datetime, timezone
        from backend.core.security import redact

        entry = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage()),
            "request_id": request_id.get(),
        }
        if record.exc_info:
            entry["exception"] = redact(self.formatException(record.exc_info))
        elif record.exc_text:
            entry["exception"] = redact(record.exc_text)
        return json.dumps(entry, ensure_ascii=False, default=str)


def json_server_logs():
    """Uvicorn's own request and error logs as JSON lines, like NEXORA's (uvicorn installs its handlers before the
    app is imported, so this runs at startup)."""
    for name in ("uvicorn", "uvicorn.access", "uvicorn.error"):
        for handler in logging.getLogger(name).handlers:
            handler.setFormatter(JsonFormatter())


logger = logging.getLogger("nexora")
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
logger.setLevel(logging.INFO)
logger.propagate = False
log = logging.getLogger("nexora.operations")


@contextmanager
def operation(name, model="none"):
    start = time.monotonic()
    outcome = "success"
    try:
        yield
    except BaseException:
        outcome = "error"
        raise
    finally:
        duration = time.monotonic() - start
        OPERATIONS.labels(name, outcome).observe(duration)
        OUTCOMES.labels(name, outcome).inc()
        if model != "none":
            MODEL_TIME.labels(model, outcome).observe(duration)
        record_span(name, outcome, duration)
        log.info("operation=%s outcome=%s duration=%.3f request_id=%s", name, outcome, duration, request_id.get())


def instrument(app):
    from backend.core.config import settings

    TARGETS.labels("api").set(settings().api_latency_target_seconds)
    TARGETS.labels("generation").set(settings().generation_target_seconds)

    @app.middleware("http")
    async def observe(request, call_next):
        identifier = incoming_request_id(request.headers.get("x-request-id"))
        token = request_id.set(identifier)
        start = time.monotonic()
        status = 500
        principal_token = scope_token = None
        try:
            from backend.core.security import workspace_write
            from backend.core.database import get_db

            from backend.core.config import settings

            if request.url.path.startswith("/api/"):
                # Who is calling and which workspace they act in; tenant queries are limited to it.
                from backend.core.security import resolve_principal
                from backend.core.tenancy import NO_WORKSPACE, current, scope

                header = request.headers.get("authorization", "")
                requested = request.headers.get("x-nexora-workspace", "")
                provider = request.app.dependency_overrides.get(get_db, get_db)
                sessions = provider()
                db = next(sessions)
                try:
                    principal = resolve_principal(db, header, int(requested) if requested.isdigit() else None)
                finally:
                    sessions.close()
                principal_token = current.set(principal)
                scope_token = scope.set(principal.workspace_id if principal else NO_WORKSPACE)
                if principal is not None:
                    request.state.actor, request.state.role = principal.actor, principal.role
                    request.state.workspace_id = principal.workspace_id
            if settings().access_users_json != "{}" and request.url.path.startswith("/api/"):
                from backend.core.security import identity

                actor, role = identity(request.headers.get("authorization", ""))
                request.state.actor, request.state.role = actor, role
            # The Alertmanager webhook authenticates with its own detection-only token in the route.
            from backend.core.security import PUBLIC_WRITES

            if request.method not in {"GET", "HEAD", "OPTIONS"} and request.url.path not in PUBLIC_WRITES:
                workspace_write(request, request.headers.get("authorization", ""))
            response = await call_next(request)
            status = response.status_code
            response.headers["X-Request-ID"] = identifier
            response.headers["traceparent"] = traceparent(identifier)
            return response
        except Exception as exc:
            from fastapi import HTTPException

            if isinstance(exc, HTTPException):
                from fastapi.responses import JSONResponse

                status = exc.status_code
                return JSONResponse({"detail": exc.detail}, status_code=status, headers={"X-Request-ID": identifier})
            raise
        finally:
            route = getattr(request.scope.get("route"), "path", "unmatched")
            if route != "/metrics":
                LATENCY.labels(route, request.method, str(status)).observe(time.monotonic() - start)
                REQUESTS.labels(route, request.method, str(status)).inc()
                log.info(
                    "request_id=%s route=%s method=%s status=%s duration=%.3f",
                    identifier,
                    route,
                    request.method,
                    status,
                    time.monotonic() - start,
                )
                from backend.core.database import get_db

                if get_db not in app.dependency_overrides:
                    from starlette.concurrency import run_in_threadpool

                    if route not in {"/health", "/metrics"}:
                        await run_in_threadpool(record_span, request.method + " " + route, str(status), time.monotonic() - start)
                    if request.method not in {"GET", "HEAD", "OPTIONS"}:
                        try:
                            from backend.core.database import SessionLocal
                            from backend.models.tables import AuditEvent

                            with SessionLocal() as db:
                                db.add(
                                    AuditEvent(
                                        actor=getattr(request.state, "actor", "local-unauthenticated"),
                                        role=getattr(request.state, "role", "local"),
                                        action=request.method + " " + route,
                                        resource=request.url.path[:250],
                                        outcome=str(status),
                                        trace_id=identifier,
                                    )
                                )
                                db.commit()
                        except Exception:
                            log.exception("Audit storage failed")
            request_id.reset(token)
            from backend.core.tenancy import current, scope

            if scope_token is not None:
                scope.reset(scope_token)
            if principal_token is not None:
                current.reset(principal_token)

    global _queue_collector
    if _queue_collector is None:
        _queue_collector = GenerationQueueCollector()
        REGISTRY.register(_queue_collector)

    @app.get("/metrics", include_in_schema=False)
    def metrics():
        return Response(generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})
