"""Repository connections and personal GitHub accounts.

Tokens never live in SQLite. Inside Kubernetes (or with KUBE_WRITE_CONFIG) they are
stored in the named ``nexora-github-connections`` Secret. In a plain local run they
fall back to an owner-only (0600) JSON file under ``data/``, the same trust level as
the repository-root ``.env`` that already holds the workspace token.
"""

import base64
import hashlib
import json
import os
import re
import threading
from pathlib import Path
from urllib.parse import urlsplit
from fastapi import HTTPException
from kubernetes import client, config
from backend.core.config import settings
from backend.services.github_service import GitHubService
from backend.models.tables import GitHubAccount, GitHubConnection, ProjectGitHubBinding

SECRET_NAME = "nexora-github-connections"
ACCOUNT_PREFIX = "account:"
_file_lock = threading.Lock()


def repository_name(value):
    value = value.strip().removesuffix("/")
    if value.startswith("https://"):
        parsed = urlsplit(value)
        if (
            parsed.hostname != "github.com"
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.port
        ):
            raise HTTPException(422, "Use a github.com repository URL without credentials, query or fragment")
        value = parsed.path.lstrip("/")
    value = value.removesuffix(".git")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9_.-]{1,100}", value) or any(
        p in {".", ".."} for p in value.split("/")
    ):
        raise HTTPException(422, "Use owner/repository or https://github.com/owner/repository")
    return value


def kubernetes_store_available():
    return bool(os.getenv("KUBERNETES_SERVICE_HOST") or settings().kube_write_config)


def credential_api():
    if os.getenv("KUBERNETES_SERVICE_HOST"):
        config.load_incluster_config()
        api = client.ApiClient()
    elif settings().kube_write_config:
        api = config.new_client_from_config(config_file=settings().kube_write_config)
    else:
        raise HTTPException(503, "Credential storage requires the configured Kubernetes workspace")
    return client.CoreV1Api(api)


def _read_file_store():
    path = Path(settings().github_credentials_file)
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "Local GitHub credential file is unreadable; reconnect the account") from exc


def _write_file_store(values):
    path = Path(settings().github_credentials_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        json.dump(values, handle)
    os.replace(temporary, path)
    os.chmod(path, 0o600)


def _update_file_store(identifier, token):
    with _file_lock:
        values = _read_file_store()
        if token is None:
            values.pop(identifier, None)
        else:
            values[identifier] = token
        _write_file_store(values)


def _patch_secret(identifier, value):
    try:
        credential_api().patch_namespaced_secret(
            SECRET_NAME, settings().kube_namespace, {"data": {identifier: value}}, _request_timeout=10
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            503, "Cannot store GitHub credential; initialize the named Secret and its scoped RBAC"
        ) from exc


def save_token(identifier, token):
    if not kubernetes_store_available():
        return _update_file_store(identifier, token)
    _patch_secret(identifier, base64.b64encode(token.encode()).decode())


def delete_token(identifier):
    if not kubernetes_store_available():
        return _update_file_store(identifier, None)
    # A null value in a merge patch removes only this key from the shared Secret.
    _patch_secret(identifier, None)


def read_token(identifier):
    if not kubernetes_store_available():
        token = _read_file_store().get(identifier)
        if not token:
            raise HTTPException(503, "GitHub credential unavailable; reconnect this repository or account")
        return token
    try:
        secret = credential_api().read_namespaced_secret(SECRET_NAME, settings().kube_namespace, _request_timeout=10)
        return base64.b64decode(secret.data[identifier]).decode()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "GitHub credential unavailable; reconnect this repository") from exc


def account_id(owner):
    return hashlib.sha256(("github-account:" + owner).encode()).hexdigest()[:32]


def owner_account(db, owner):
    return db.get(GitHubAccount, account_id(owner))


def account_token(db, owner):
    account = owner_account(db, owner)
    if not account:
        raise HTTPException(409, "Connect your GitHub account first")
    return read_token(account.id)


def connection_token(db, row):
    if row.credential_ref == "workspace":
        return None
    if row.credential_ref.startswith(ACCOUNT_PREFIX):
        account = db.get(GitHubAccount, row.credential_ref.removeprefix(ACCOUNT_PREFIX))
        if not account:
            raise HTTPException(
                409, "This repository was connected through a GitHub account that is now disconnected; reconnect it"
            )
        return read_token(account.id)
    return read_token(row.credential_ref)


def visible(row, actor, role):
    """Connections are private to their creator. Platform operators, and only they, also see legacy unowned rows
    (those use the platform's own credential). Workspace accounts never reach another user's credential."""
    from backend.core.tenancy import current

    principal = current.get()
    platform = principal is None or principal.platform
    if row.created_by == actor and actor:
        return True
    return platform and (not row.created_by or role == "operator")


def connection(db, identifier, actor=None, role=None):
    row = db.get(GitHubConnection, identifier)
    if not row or (actor is not None and not visible(row, actor, role)):
        raise HTTPException(404, "GitHub connection not found")
    return row


def service(db, identifier):
    row = connection(db, identifier)
    return GitHubService(repository=row.repository, token=connection_token(db, row))


def project_service(db, project_id):
    """The GitHub client for a project's linked repository. A workspace account must link its own repository:
    NEXORA never falls back to the platform owner's GitHub credential for it."""
    from backend.core.tenancy import current

    binding = db.get(ProjectGitHubBinding, project_id)
    principal = current.get()
    if principal is not None and not principal.platform:
        if not binding:
            raise HTTPException(409, "Connect your GitHub account and link a repository to this project first")
        connection(db, binding.connection_id, principal.actor, principal.role)
        return service(db, binding.connection_id)
    return service(db, binding.connection_id) if binding else GitHubService()


def project_repository(db, project_id):
    from backend.core.tenancy import current

    binding = db.get(ProjectGitHubBinding, project_id)
    if binding:
        return connection(db, binding.connection_id).repository
    principal = current.get()
    return settings().github_repository if principal is None or principal.platform else ""


def public_connection(row):
    return {
        "id": row.id,
        "repository": row.repository,
        "default_branch": row.default_branch,
        "account": row.account,
        "permissions": row.permissions,
        "created_at": row.created_at,
        "credential": credential_label(row),
    }


def credential_label(row):
    if row.credential_ref == "workspace":
        return "workspace credential"
    if row.credential_ref.startswith(ACCOUNT_PREFIX):
        return "your GitHub account"
    return "repository token"
