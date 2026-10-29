import hashlib
import hmac
import json
import re
from pathlib import PurePosixPath
from fastapi import Header, HTTPException
from backend.core.config import settings


def admin(authorization: str = Header(default="")):
    token = settings().admin_token
    if not token:
        raise HTTPException(503, "Set ADMIN_TOKEN to enable sensitive actions")
    if not hmac.compare_digest(authorization, "Bearer " + token):
        raise HTTPException(401, "Administrator authorization required")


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
