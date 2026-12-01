"""NEXORA accounts, workspaces and personal access tokens (multi-tenant Phase 1).

- The pre-existing owner identity (``local-admin``, the ADMIN_TOKEN holder) becomes the platform owner and the
  admin of workspace 1, which keeps every project created before multi-tenancy.
- A developer registers on their own and becomes the admin of a new personal workspace.
- Tokens are ``nxr_`` + 32 random bytes. Only the SHA-256 is stored; the value is returned exactly once.
"""
import hashlib
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import func, select

from backend.core.config import settings
from backend.core.tenancy import OWNER_WORKSPACE, Principal
from backend.models.tables import AccessToken, User, Workspace, WorkspaceMember

OWNER = "local-admin"
TOKEN_PREFIX = "nxr_"
USERNAME = re.compile(r"[a-z][a-z0-9-]{2,29}")
RESERVED = {OWNER, "admin", "administrator", "root", "owner", "nexora", "system", "platform", "default", "api",
            "github", "support", "security", "operator"}
WORKSPACE_ROLES = {"admin", "developer", "viewer"}
LEGACY_ROLE = {"admin": "developer", "developer": "developer", "viewer": "viewer"}
_register_lock = threading.Lock()
_register_times: dict[str, list[float]] = {}


def now():
    return datetime.now(timezone.utc)


def aware(value):
    return value if value is None or value.tzinfo else value.replace(tzinfo=timezone.utc)


def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def ensure_owner(db):
    """Workspace 1 and its admin, the platform owner ``local-admin``. Idempotent; writes only when something is
    missing, so the per-request owner lookup costs reads only."""
    changed = False
    owner = db.scalar(select(User).where(User.username == OWNER))
    if owner is None:
        owner = User(username=OWNER, platform_owner=True)
        db.add(owner)
        db.flush()
        changed = True
    if db.get(Workspace, OWNER_WORKSPACE) is None:
        db.add(Workspace(id=OWNER_WORKSPACE, slug="owner", name="Owner workspace", owner_user_id=owner.id))
        db.flush()
        changed = True
    if db.scalar(select(WorkspaceMember).where(WorkspaceMember.workspace_id == OWNER_WORKSPACE,
                                               WorkspaceMember.user_id == owner.id)) is None:
        db.add(WorkspaceMember(workspace_id=OWNER_WORKSPACE, user_id=owner.id, role="admin"))
        changed = True
    if changed:
        db.commit()
    return owner


def _rate_limited(client):
    limit = settings().registration_per_hour
    moment = time.monotonic()
    with _register_lock:
        recent = [t for t in _register_times.get(client, []) if moment - t < 3600]
        if len(recent) >= limit:
            _register_times[client] = recent
            return True
        _register_times[client] = recent + [moment]
        return False


def register(db, username, client="unknown"):
    """A new user, their personal workspace (they are its admin) and a first full-scope token."""
    cfg = settings()
    if not cfg.registration_open:
        raise HTTPException(403, "Registration is closed on this NEXORA platform")
    username = (username or "").strip().lower()
    if not USERNAME.fullmatch(username) or username in RESERVED:
        raise HTTPException(422, "Choose a username of 3-30 characters: lowercase letters, digits and hyphens, starting "
                                 "with a letter")
    if _rate_limited(client):
        raise HTTPException(429, "Too many registrations from this address; try again later")
    ensure_owner(db)
    if db.scalar(select(func.count()).select_from(User)) >= cfg.registration_max_users:
        raise HTTPException(403, "This NEXORA platform has reached its account limit")
    if db.scalar(select(User).where(User.username == username)) or db.scalar(select(Workspace).where(Workspace.slug == username)):
        raise HTTPException(409, "That username is taken")
    user = User(username=username)
    db.add(user)
    db.flush()
    workspace = Workspace(slug=username, name=f"{username} workspace", owner_user_id=user.id)
    db.add(workspace)
    db.flush()
    db.add(WorkspaceMember(workspace_id=workspace.id, user_id=user.id, role="admin"))
    token, row = issue(db, user, workspace.id, "first token")
    db.commit()
    return user, workspace, token, row


def issue(db, user, workspace_id, name, days=None, scope="full"):
    cfg = settings()
    days = cfg.token_default_days if days is None else days
    if not 1 <= days <= cfg.token_max_days:
        raise HTTPException(422, f"Token lifetime must be 1-{cfg.token_max_days} days")
    if scope not in {"full", "read"}:
        raise HTTPException(422, "Token scope must be full or read")
    name = (name or "").strip()[:60] or "token"
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    row = AccessToken(user_id=user.id, workspace_id=workspace_id, name=name, prefix=token[:12],
                      token_hash=hash_token(token), scope=scope, expires_at=now() + timedelta(days=days))
    db.add(row)
    db.flush()
    return token, row


def membership(db, user_id, workspace_id):
    return db.scalar(select(WorkspaceMember).where(WorkspaceMember.user_id == user_id,
                                                   WorkspaceMember.workspace_id == workspace_id))


def resolve(db, token, requested_workspace=None, credential=""):
    """The Principal behind a NEXORA personal token, or None when it is unknown, revoked or expired."""
    if not token.startswith(TOKEN_PREFIX):
        return None
    row = db.scalar(select(AccessToken).where(AccessToken.token_hash == hash_token(token)))
    if row is None or row.revoked_at is not None or (row.expires_at and aware(row.expires_at) <= now()):
        return None
    user = db.get(User, row.user_id)
    if user is None or user.disabled_at is not None:
        return None
    workspace_id = row.workspace_id
    if requested_workspace and requested_workspace != workspace_id:
        if membership(db, user.id, requested_workspace) is None:
            raise HTTPException(403, "Not a member of that workspace")
        workspace_id = requested_workspace
    member = membership(db, user.id, workspace_id)
    if member is None:
        return None
    if row.last_used_at is None or now() - aware(row.last_used_at) > timedelta(minutes=5):
        row.last_used_at = now()
        db.commit()
    role = "operator" if user.platform_owner else LEGACY_ROLE.get(member.role, "viewer")
    return Principal(actor=user.username, role=role, workspace_id=workspace_id, workspace_role=member.role,
                     platform=user.platform_owner, user_id=user.id, token_id=row.id, token_scope=row.scope,
                     credential=credential)


def token_view(row):
    return {"id": row.id, "name": row.name, "prefix": row.prefix, "scope": row.scope,
            "workspace_id": row.workspace_id, "created_at": row.created_at, "expires_at": row.expires_at,
            "last_used_at": row.last_used_at, "revoked": row.revoked_at is not None}


def workspaces(db, user_id):
    rows = db.execute(select(Workspace, WorkspaceMember.role).join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
                      .where(WorkspaceMember.user_id == user_id).order_by(Workspace.id)).all()
    return [{"id": w.id, "slug": w.slug, "name": w.name, "role": role} for w, role in rows]
