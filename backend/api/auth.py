"""Accounts and personal access tokens.

``POST /api/auth/register`` is the only anonymous write: it creates the caller's account, a personal workspace they
administer and a first token, returned once. Every other route needs an authenticated caller and only ever
touches the caller's own tokens.
"""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.core.database import get_db
from backend.core.tenancy import current
from backend.models.tables import AccessToken, User
from backend.services import accounts

router = APIRouter(prefix="/api/auth", tags=["Accounts"])


class Registration(BaseModel):
    username: str = Field(min_length=3, max_length=30)


class NewToken(BaseModel):
    name: str = Field(default="token", max_length=60)
    days: int | None = Field(default=None, ge=1, le=3650)
    scope: str = Field(default="full", pattern="^(full|read)$")


def me():
    principal = current.get()
    if principal is None:
        raise HTTPException(401, "Workspace authentication required")
    return principal


def personal(db, principal):
    """The caller's account. Configured ACCESS_USERS_JSON identities have no account and cannot hold tokens."""
    if principal.user_id is None:
        raise HTTPException(409, "This identity is configured on the server and has no personal tokens; sign in with "
                                 "ADMIN_TOKEN or a personal token instead")
    user = db.get(User, principal.user_id)
    if user is None:
        raise HTTPException(401, "Account not found")
    return user


@router.post("/register", status_code=201)
def register(body: Registration, request: Request, db: Session = Depends(get_db)):
    client = request.client.host if request.client else "unknown"
    user, workspace, token, row = accounts.register(db, body.username, client)
    return {"username": user.username, "workspace": {"id": workspace.id, "slug": workspace.slug, "name": workspace.name,
                                                     "role": "admin"},
            "token": token, "token_id": row.id, "expires_at": row.expires_at,
            "note": "Store this token now; NEXORA keeps only its hash and cannot show it again."}


@router.get("/whoami")
def whoami(db: Session = Depends(get_db)):
    principal = me()
    return {"actor": principal.actor, "role": principal.role, "platform_owner": principal.platform,
            "workspace_id": principal.workspace_id, "workspace_role": principal.workspace_role,
            "token_scope": principal.token_scope,
            "workspaces": accounts.workspaces(db, principal.user_id) if principal.user_id else
            [{"id": principal.workspace_id, "slug": "owner", "name": "Owner workspace", "role": principal.workspace_role}]}


@router.post("/tokens", status_code=201)
def create_token(body: NewToken, db: Session = Depends(get_db)):
    principal = me()
    if principal.token_scope == "read":
        raise HTTPException(403, "A read-only token cannot create tokens")
    user = personal(db, principal)
    token, row = accounts.issue(db, user, principal.workspace_id, body.name, body.days, body.scope)
    db.commit()
    return {**accounts.token_view(row), "token": token,
            "note": "Store this token now; NEXORA keeps only its hash and cannot show it again."}


@router.get("/tokens")
def list_tokens(db: Session = Depends(get_db)):
    user = personal(db, me())
    rows = db.scalars(select(AccessToken).where(AccessToken.user_id == user.id).order_by(AccessToken.id.desc()))
    return [accounts.token_view(r) for r in rows]


def own_token(db, user, token_id):
    row = db.get(AccessToken, token_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(404, "Token not found")
    return row


@router.delete("/tokens/{token_id}")
def revoke_token(token_id: int, db: Session = Depends(get_db)):
    principal = me()
    row = own_token(db, personal(db, principal), token_id)
    if row.revoked_at is None:
        row.revoked_at = accounts.now()
        db.commit()
    return accounts.token_view(row)


@router.post("/tokens/{token_id}/rotate", status_code=201)
def rotate_token(token_id: int, db: Session = Depends(get_db)):
    """A new token with the same name, scope and workspace; the old one stops working immediately."""
    principal = me()
    if principal.token_scope == "read":
        raise HTTPException(403, "A read-only token cannot rotate tokens")
    user = personal(db, principal)
    old = own_token(db, user, token_id)
    if old.revoked_at is not None:
        raise HTTPException(409, "That token is already revoked")
    token, row = accounts.issue(db, user, old.workspace_id, old.name, None, old.scope)
    old.revoked_at = accounts.now()
    db.commit()
    return {**accounts.token_view(row), "token": token, "replaces": old.id}


@router.post("/logout")
def logout(db: Session = Depends(get_db)):
    """Revokes the personal token used for this request. ADMIN_TOKEN is a server setting and is not revoked."""
    principal = me()
    if principal.token_id is None:
        return {"revoked": False, "detail": "This credential is a server setting; remove it from this device instead"}
    row = db.get(AccessToken, principal.token_id)
    row.revoked_at = accounts.now()
    db.commit()
    return {"revoked": True, "token_id": row.id}
