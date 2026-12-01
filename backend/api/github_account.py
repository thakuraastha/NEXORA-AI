"""Personal GitHub account: link it once, then pick or create repositories from it.

Each NEXORA user (the actor behind their workspace token) links at most one GitHub
account. The token is verified against GitHub, kept in the credential store (never
SQLite, never returned), and reused for repositories connected through the account.
"""

import re
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, SecretStr, StrictBool
from sqlalchemy import select
from sqlalchemy.orm import Session
from backend.api import repositories
from backend.core.database import get_db
from backend.core.security import admin
from backend.models.tables import GitHubAccount, GitHubConnection
from backend.services import github_connections as connections
from backend.services.github_service import GitHubAccountClient

router = APIRouter(prefix="/api/github/account", tags=["GitHub account"], dependencies=[Depends(admin)])
BROAD_SCOPES = {"delete_repo", "codespace", "audit_log", "copilot", "user", "write:packages", "site_admin"}
TOKEN_HELP = (
    "Create a token at https://github.com/settings/personal-access-tokens/new with Contents and Pull requests "
    "read/write (add Workflows to publish CI files), or a classic token with the repo scope."
)


class AccountRequest(BaseModel):
    token: SecretStr


class RepositoryRequest(BaseModel):
    repository: str = Field(max_length=300)


class NewRepository(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    private: StrictBool = True
    description: str = Field(default="", max_length=350)


def token_kind(token):
    for prefix, kind in [("github_pat_", "fine-grained"), ("ghp_", "classic"), ("gho_", "oauth")]:
        if token.startswith(prefix):
            return kind
    return "unknown"


def account_view(account):
    if not account:
        return {"connected": False, "help": TOKEN_HELP}
    scopes = [s.strip() for s in account.scopes.split(",") if s.strip()]
    warnings = []
    if scopes and "repo" not in scopes:
        warnings.append("This classic token lacks the repo scope, so private repositories and pull requests may fail.")
    broad = [s for s in scopes if s.startswith(("admin:", "delete")) or s in BROAD_SCOPES]
    if broad:
        warnings.append(
            "This token grants more than NEXORA needs ("
            + ", ".join(broad)
            + "). Consider replacing it with a token limited to repo and workflow, or a fine-grained token."
        )
    return {
        "connected": True,
        "login": account.login,
        "name": account.name,
        "html_url": account.html_url,
        "avatar_url": account.avatar_url,
        "scopes": scopes,
        "warnings": warnings,
        "created_at": account.created_at,
    }


def actor(request):
    return request.state.actor


def account_client(db, request):
    return GitHubAccountClient(connections.account_token(db, actor(request)))


@router.get("")
def get_account(request: Request, db: Session = Depends(get_db)):
    return account_view(connections.owner_account(db, actor(request)))


@router.post("", status_code=201)
def link_account(body: AccountRequest, request: Request, db: Session = Depends(get_db)):
    token = body.token.get_secret_value().strip()
    if not token or len(token) > 300 or any(ord(c) < 33 or ord(c) > 126 for c in token):
        raise HTTPException(422, "Enter a single-line GitHub personal access token. " + TOKEN_HELP)
    return store_account(db, actor(request), token)


def store_account(db, owner, token):
    """Verify a GitHub token for its account and keep it in the credential store for this NEXORA user."""
    try:
        user, headers = GitHubAccountClient(token).user()
    except HTTPException as exc:
        raise HTTPException(403, "GitHub rejected this token. Check that it is current and not revoked.") from exc
    if not isinstance(user, dict) or not user.get("login"):
        raise HTTPException(502, "GitHub did not return an account for this token")
    identifier = connections.account_id(owner)
    connections.save_token(identifier, token)
    account = db.get(GitHubAccount, identifier) or GitHubAccount(id=identifier, owner=owner)
    account.login = str(user["login"])[:100]
    account.name = str(user.get("name") or "")[:200]
    account.html_url = str(user.get("html_url") or "https://github.com/" + account.login)[:300]
    account.avatar_url = str(user.get("avatar_url") or "")[:300]
    account.scopes = str(headers.get("x-oauth-scopes", ""))[:300]
    db.merge(account)
    db.commit()
    return {**account_view(account), "token_kind": token_kind(token)}


@router.delete("")
def unlink_account(request: Request, db: Session = Depends(get_db)):
    account = connections.owner_account(db, actor(request))
    if not account:
        return account_view(None)
    connections.delete_token(account.id)
    db.delete(account)
    db.commit()
    # Repositories connected through the account remain listed but cannot be used until it is relinked.
    return account_view(None)


@router.get("/repositories")
def list_repositories(request: Request, db: Session = Depends(get_db)):
    account = connections.owner_account(db, actor(request))
    linked = {
        row.repository.lower(): row.id
        for row in db.scalars(
            select(GitHubConnection).where(
                GitHubConnection.created_by == actor(request),
                GitHubConnection.credential_ref == connections.ACCOUNT_PREFIX + (account.id if account else ""),
            )
        )
    }
    items = account_client(db, request).repositories()
    return [
        {
            "full_name": item["full_name"],
            "private": bool(item.get("private")),
            "default_branch": item.get("default_branch") or "",
            "html_url": item.get("html_url", "https://github.com/" + item["full_name"]),
            "can_push": bool((item.get("permissions") or {}).get("push")),
            "updated_at": item.get("updated_at"),
            "connection_id": linked.get(item["full_name"].lower()),
        }
        for item in items
        if isinstance(item, dict) and item.get("full_name")
    ]


def connect_through_account(db, request, repository):
    account = connections.owner_account(db, actor(request))
    if not account:
        raise HTTPException(409, "Connect your GitHub account first")
    return repositories.register_connection(
        db,
        repository,
        credential_ref=connections.ACCOUNT_PREFIX + account.id,
        token=connections.read_token(account.id),
        created_by=actor(request),
    )


@router.post("/repositories/connect", status_code=201)
def connect_repository(body: RepositoryRequest, request: Request, db: Session = Depends(get_db)):
    return connect_through_account(db, request, connections.repository_name(body.repository))


@router.post("/repositories", status_code=201)
def create_repository(body: NewRepository, request: Request, db: Session = Depends(get_db)):
    name = body.name.strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", name) or name in {".", ".."} or name.endswith(".git"):
        raise HTTPException(422, "Use letters, digits, '.', '-' or '_' for the repository name")
    created = account_client(db, request).create_repository(name, body.private, body.description.strip())
    if not isinstance(created, dict) or not created.get("full_name"):
        raise HTTPException(502, "GitHub did not confirm the new repository")
    return {**connect_through_account(db, request, created["full_name"]), "html_url": created.get("html_url", "")}


# --------------------------------------------------------------------------- device flow
# `nexora github connect`: the user enters a short code at github.com/login/device and approves the NEXORA OAuth
# App for *their own* GitHub account. The device flow needs only the public client ID, never a client secret.
# The device code stays on the server, bound to the NEXORA user who started it.
DEVICE_SCOPES = "repo workflow read:user"
_flows: dict[str, dict] = {}
_flows_lock = __import__("threading").Lock()


def github_form(url, data):
    import httpx

    response = httpx.post(url, data=data, headers={"Accept": "application/json"}, timeout=15)
    response.raise_for_status()
    return response.json()


class DevicePoll(BaseModel):
    flow: str = Field(min_length=16, max_length=64)


@router.post("/device", status_code=201)
def start_device_flow(request: Request):
    import secrets
    import time

    from backend.core.config import settings

    client_id = settings().github_oauth_client_id
    if not client_id:
        raise HTTPException(503, "GitHub sign-in is not configured on this NEXORA platform (GITHUB_OAUTH_CLIENT_ID). "
                                 + TOKEN_HELP)
    try:
        answer = github_form("https://github.com/login/device/code", {"client_id": client_id, "scope": DEVICE_SCOPES})
    except Exception as exc:
        raise HTTPException(502, f"GitHub device sign-in could not start: {type(exc).__name__}") from exc
    if not answer.get("device_code") or not answer.get("user_code"):
        raise HTTPException(502, "GitHub did not start a device sign-in: " + str(answer.get("error_description") or answer.get("error") or "no code"))
    flow = secrets.token_urlsafe(24)
    with _flows_lock:
        moment = time.monotonic()
        for key in [k for k, v in _flows.items() if v["expires"] < moment]:
            del _flows[key]
        _flows[flow] = {"owner": actor(request), "device_code": answer["device_code"],
                        "interval": int(answer.get("interval") or 5),
                        "expires": moment + int(answer.get("expires_in") or 900)}
    return {"flow": flow, "user_code": answer["user_code"],
            "verification_uri": answer.get("verification_uri") or "https://github.com/login/device",
            "interval": int(answer.get("interval") or 5), "expires_in": int(answer.get("expires_in") or 900)}


@router.post("/device/poll")
def poll_device_flow(body: DevicePoll, request: Request, db: Session = Depends(get_db)):
    import time

    from backend.core.config import settings

    with _flows_lock:
        state = _flows.get(body.flow)
    if state is None or state["owner"] != actor(request):
        raise HTTPException(404, "Unknown or expired GitHub sign-in; start again")
    if state["expires"] < time.monotonic():
        with _flows_lock:
            _flows.pop(body.flow, None)
        return {"status": "expired"}
    try:
        answer = github_form("https://github.com/login/oauth/access_token", {
            "client_id": settings().github_oauth_client_id, "device_code": state["device_code"],
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code"})
    except Exception as exc:
        raise HTTPException(502, f"GitHub did not answer the sign-in check: {type(exc).__name__}") from exc
    error = answer.get("error")
    if error in {"authorization_pending", "slow_down"}:
        if error == "slow_down":
            state["interval"] += 5
        return {"status": "pending", "interval": state["interval"]}
    with _flows_lock:
        _flows.pop(body.flow, None)
    if error:
        return {"status": "denied" if error == "access_denied" else "expired" if error == "expired_token" else "failed",
                "detail": str(answer.get("error_description") or error)[:200]}
    token = answer.get("access_token")
    if not token:
        raise HTTPException(502, "GitHub returned no access token")
    return {"status": "linked", **store_account(db, actor(request), token)}
