import hashlib
import hmac
import json
import re
from pathlib import PurePosixPath
from fastapi import Depends, Header, HTTPException, Request
from backend.core.config import settings


# What a workspace principal (a registered developer, not the platform) may change. Everything else stays with
# the platform owner until workspaces get their own namespaces (Phase 2): the shared release target, backups,
# audit, self-healing, research settings, platform pipelines and GitOps.
WORKSPACE_API = ("/api/auth/", "/api/access", "/api/projects", "/api/generate", "/api/generation-jobs",
                 "/api/generation-plans", "/api/generation-capabilities", "/api/models", "/api/analyze",
                 "/api/github/account", "/api/repositories/")
PUBLIC_WRITES = {"/api/healing/alerts", "/api/alerts", "/api/auth/register"}


def credential(authorization):
    return hashlib.sha256((authorization or "").encode()).hexdigest()


def resolve_principal(db, authorization, requested_workspace=None):
    """The Principal behind an Authorization header, or None. Configured users and ADMIN_TOKEN keep their exact
    previous meaning (platform identities in the owner workspace); ``nxr_`` tokens are personal tokens."""
    from backend.core.tenancy import OWNER_WORKSPACE, Principal

    cfg = settings()
    cred = credential(authorization)
    for name, info in json.loads(cfg.access_users_json).items():
        token = info.get("token", "")
        if token and hmac.compare_digest(authorization.encode(), ("Bearer " + token).encode()):
            role = info.get("role", "viewer")
            return Principal(actor=name, role=role, workspace_id=OWNER_WORKSPACE,
                             workspace_role="admin" if role == "operator" else role, platform=True, credential=cred)
    if cfg.admin_token and hmac.compare_digest(authorization.encode(), ("Bearer " + cfg.admin_token).encode()):
        from backend.services import accounts

        owner = accounts.ensure_owner(db) if db is not None else None
        return Principal(actor=accounts.OWNER, role="operator", workspace_id=OWNER_WORKSPACE, workspace_role="admin",
                         platform=True, user_id=owner.id if owner else None, credential=cred)
    if db is not None and authorization.startswith("Bearer nxr_"):
        from backend.services import accounts

        return accounts.resolve(db, authorization.removeprefix("Bearer "), requested_workspace, cred)
    return None


def identity(authorization):
    from backend.core.tenancy import current

    principal = current.get()
    if principal is not None and principal.credential == credential(authorization):
        return principal.actor, principal.role
    cfg = settings()
    users = json.loads(cfg.access_users_json)
    for name, info in users.items():
        token = info.get("token", "")
        if token and hmac.compare_digest(authorization.encode(), ("Bearer " + token).encode()):
            return name, info.get("role", "viewer")
    if cfg.admin_token and hmac.compare_digest(authorization.encode(), ("Bearer " + cfg.admin_token).encode()):
        return "local-admin", "operator"
    raise HTTPException(401, "Workspace authentication required")


def admin(request: Request, authorization: str = Header(default="")):
    from backend.core.tenancy import current

    actor, role = identity(authorization)
    principal = current.get()
    if principal is not None and principal.credential == credential(authorization) and not principal.platform:
        if not request.url.path.startswith(WORKSPACE_API):
            raise HTTPException(403, "Platform owner access required; workspace accounts manage their own projects, "
                                     "tokens and GitHub connection")
        if principal.token_scope == "read" and request.method not in {"GET", "HEAD", "OPTIONS"}:
            raise HTTPException(403, "This token is read-only")
    required = (
        "operator"
        if any(part in request.url.path for part in ["/deployments/", "/deliveries/", "/backups", "/audit", "/healing/", "/research/"])
        else "developer"
    )
    if {"viewer": 0, "developer": 1, "operator": 2}.get(role, -1) < {"developer": 1, "operator": 2}[required]:
        raise HTTPException(403, f"{required.title()} access required")
    request.state.actor, request.state.role = actor, role


def operator_required(request: Request, _authenticated: None = Depends(admin)):
    """Separation of duties: approving source, releases, rollbacks, deliveries, self-healing redeploys and
    incident edits needs the operator role, whatever the URL path. A developer who wrote or generated a change
    cannot also authorise it. ADMIN_TOKEN and operators in ACCESS_USERS_JSON keep operator access; the resolved
    identity is on request.state.actor for the approval record."""
    if getattr(request.state, "role", None) != "operator":
        raise HTTPException(403, "Operator access required: approvals and releases are separated from development")


def healing_webhook(authorization: str = Header(default="")):
    """Alertmanager's credential: it may only report detections, never approve or apply anything."""
    token = settings().healing_webhook_token
    if not token:
        raise HTTPException(503, "Self-healing webhook is not configured")
    if not hmac.compare_digest(authorization.encode(), ("Bearer " + token).encode()):
        raise HTTPException(401, "Invalid self-healing webhook credential")


def workspace_write(request: Request, authorization: str = Header(default="")):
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
    # Never consume a physical newline, decorator, annotation, or JSON delimiter.
    pattern = r'''(?i)(?P<prefix>["']?(?:authorization|password|passwd|token|api[_-]?key|secret)["']?[ \t]*[:=][ \t]*(?:bearer[ \t]+)?)(?P<value>"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;"'\\:{}()\[\]]+)'''

    def replacement(match):
        value = match.group("value")
        if value in {"str", "int", "bool", "bytes", "None", "Optional"}:
            return match.group(0)
        quote = value[0] if value.startswith(('"', "'")) else ""
        return match.group("prefix") + quote + "[REDACTED]" + quote

    text = re.sub(pattern, replacement, text)
    text = re.sub(r"(?i)(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|sk-[A-Za-z0-9_-]{12,})", "[REDACTED]", text)
    return re.sub(
        r"-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----", "[REDACTED PRIVATE KEY]", text, flags=re.S
    )


def redact_tree(value):
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        sensitive = r"(?i)(?:.*[_-])?(?:password|passwd|token|secret|api[_-]?key|authorization|private[_-]?key)"
        return {
            key: "[REDACTED]" if re.fullmatch(sensitive, str(key)) else
            redact_python(item) if isinstance(item, str) and (str(key).endswith(".py") or key in {"source", "before", "after"}) else
            redact_tree(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_tree(item) for item in value]
    return value


def redact_python(source):
    """Mask literal credentials, preserving variable expressions and decorators."""
    import ast

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return redact(source)
    sensitive = re.compile(r"(?i)(?:.*[_-])?(?:password|passwd|token|secret|api[_-]?key|authorization|private[_-]?key)")
    private_literals = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(sensitive.fullmatch(getattr(target, "id", getattr(target, "attr", ""))) for target in targets):
                private_literals.add(id(node.value))
        elif isinstance(node, ast.keyword) and sensitive.fullmatch(node.arg or ""):
            private_literals.add(id(node.value))
        elif isinstance(node, ast.Dict):
            private_literals.update(id(v) for k, v in zip(node.keys, node.values) if isinstance(k, ast.Constant) and isinstance(k.value, str) and sensitive.fullmatch(k.value))
    lines = source.encode().splitlines(keepends=True)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))
    edits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            clean = "[REDACTED]" if id(node) in private_literals else redact(node.value)
            if clean != node.value:
                edits.append((starts[node.lineno - 1] + node.col_offset, starts[node.end_lineno - 1] + node.end_col_offset, repr(clean).encode()))
    result = source.encode()
    for start, end, replacement in sorted(edits, reverse=True):
        result = result[:start] + replacement + result[end:]
    return result.decode()
