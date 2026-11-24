"""Repository-scoped connections. PATs stay in a named Kubernetes Secret, not SQLite."""

import base64
import re
from urllib.parse import urlsplit
from fastapi import HTTPException
from kubernetes import client, config
from backend.core.config import settings
from backend.services.github_service import GitHubService
from backend.models.tables import GitHubConnection, ProjectGitHubBinding

SECRET_NAME = "nexora-github-connections"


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


def credential_api():
    import os

    if os.getenv("KUBERNETES_SERVICE_HOST"):
        config.load_incluster_config()
        api = client.ApiClient()
    elif settings().kube_write_config:
        api = config.new_client_from_config(config_file=settings().kube_write_config)
    else:
        raise HTTPException(503, "Credential storage requires the configured Kubernetes workspace")
    return client.CoreV1Api(api)


def save_token(identifier, token):
    try:
        credential_api().patch_namespaced_secret(
            SECRET_NAME,
            settings().kube_namespace,
            {"data": {identifier: base64.b64encode(token.encode()).decode()}},
            _request_timeout=10,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            503, "Cannot store GitHub credential; initialize the named Secret and its scoped RBAC"
        ) from exc


def read_token(identifier):
    try:
        secret = credential_api().read_namespaced_secret(SECRET_NAME, settings().kube_namespace, _request_timeout=10)
        return base64.b64decode(secret.data[identifier]).decode()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "GitHub credential unavailable; reconnect this repository") from exc


def connection(db, identifier):
    row = db.get(GitHubConnection, identifier)
    if not row:
        raise HTTPException(404, "GitHub connection not found")
    return row


def service(db, identifier):
    row = connection(db, identifier)
    token = None if row.credential_ref == "workspace" else read_token(row.credential_ref)
    return GitHubService(repository=row.repository, token=token)


def project_service(db, project_id):
    binding = db.get(ProjectGitHubBinding, project_id)
    return service(db, binding.connection_id) if binding else GitHubService()


def project_repository(db, project_id):
    binding = db.get(ProjectGitHubBinding, project_id)
    return connection(db, binding.connection_id).repository if binding else settings().github_repository


def public_connection(row):
    return {
        "id": row.id,
        "repository": row.repository,
        "default_branch": row.default_branch,
        "account": row.account,
        "permissions": row.permissions,
        "created_at": row.created_at,
        "credential": "workspace credential" if row.credential_ref == "workspace" else "Kubernetes Secret",
    }
