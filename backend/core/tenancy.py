"""Who is calling and which workspace they act in.

Every HTTP request resolves to a Principal (or none, for anonymous callers). The request's workspace becomes
the tenant scope: every ORM query on a tenant model (projects, generation jobs and plans) is filtered to it
in backend/core/database.py, so an endpoint cannot forget the check. Background workers run without a scope
and see all rows; they act on rows that were stamped with their workspace when created.

Roles are kept on two axes so no existing check widens by accident:
- ``role`` is the legacy platform capability (viewer / developer / operator). ``operator`` is reserved for the
  platform owner and the operators configured in ACCESS_USERS_JSON.
- ``workspace_role`` is admin / developer / viewer inside ``workspace_id``. A self-registered developer is the
  admin of their own workspace and acts as a legacy ``developer`` everywhere else.
"""
import contextvars
from dataclasses import dataclass

OWNER_WORKSPACE = 1  # holds every project created before multi-tenancy
NO_WORKSPACE = -1  # anonymous callers: tenant data matches nothing


@dataclass(frozen=True)
class Principal:
    actor: str
    role: str
    workspace_id: int
    workspace_role: str
    platform: bool
    user_id: int | None = None
    token_id: int | None = None
    token_scope: str = "full"
    credential: str = ""  # sha256 of the Authorization header that produced this principal


current = contextvars.ContextVar("nexora_principal", default=None)
# None: no tenant filter (background workers, migrations). An int: the workspace every tenant query is limited to.
scope = contextvars.ContextVar("nexora_workspace_scope", default=None)
