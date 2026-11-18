import hashlib
import hmac
import json
import re
from pathlib import PurePosixPath
from fastapi import Header, HTTPException, Request
from backend.core.config import settings


def identity(authorization):
    cfg = settings()
    users = json.loads(cfg.access_users_json)
    for name, info in users.items():
        token = info.get("token", "")
        if token and hmac.compare_digest(authorization, "Bearer " + token):
            return name, info.get("role", "viewer")
    if cfg.admin_token and hmac.compare_digest(authorization, "Bearer " + cfg.admin_token):
        return "local-admin", "operator"
    raise HTTPException(401, "Workspace authentication required")


def admin(request: Request, authorization: str = Header(default="")):
    actor, role = identity(authorization)
    required = (
        "operator"
        if any(part in request.url.path for part in ["/deployments/", "/deliveries/", "/backups", "/audit"])
        else "developer"
    )
    if {"viewer": 0, "developer": 1, "operator": 2}.get(role, -1) < {"developer": 1, "operator": 2}[required]:
        raise HTTPException(403, f"{required.title()} access required")
    request.state.actor, request.state.role = actor, role


def workspace_write(request: Request, authorization: str = Header(default="")):
    if settings().access_users_json != "{}":
        admin(request, authorization)


def safe_path(value: str):
    p = PurePosixPath(value)
    if not value or p.is_absolute() or ".." in p.parts or "\\" in value or str(p) != value:
        raise ValueError("Unsafe file path")
    return value


def editable_path(value):
    safe_path(value)
    if value not in {"app/main.py", "tests/test_main.py", "requirements.txt", "README.md"}:
        raise ValueError("File is outside the approved patch allowlist")
    return value


def content_hash(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def redact(text):
    text = re.sub(
        r"(?i)(authorization\s*[:=]\s*(?:bearer\s+)?|(?:password|token|api[_-]?key|secret)\s*[:=]\s*)[^\s,;]+",
        r"\1[REDACTED]",
        text,
    )
    text = re.sub(r"(?i)(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|sk-[A-Za-z0-9_-]{12,})", "[REDACTED]", text)
    return re.sub(
        r"-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----", "[REDACTED PRIVATE KEY]", text, flags=re.S
    )
