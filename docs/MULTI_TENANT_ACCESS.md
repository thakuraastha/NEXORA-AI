# NEXORA multi-tenant access — Phase 1

Phase 1 turns NEXORA from one shared owner workspace into accounts with their own workspaces, personal tokens
and their own GitHub connection. The owner's existing access is unchanged. Phase 2 (below) adds a Kubernetes
namespace per workspace and isolates RAG and monitoring data.

## Two ways in

| Who | How | Workspace |
|---|---|---|
| **Owner, on any laptop** | `nexora login` with the existing ADMIN_TOKEN, or a personal token created with `nexora token create` | Workspace 1 (every project created before multi-tenancy), platform owner |
| **A developer, on their own** | `nexora register <username>` creates the account, a personal workspace they administer and a first token | Their own workspace, admin |

Nothing is bound to a laptop, browser or IP address: a token works wherever it is presented, until it expires
or is revoked. Profiles keep several identities apart on one laptop (`nexora --profile owner login`).

## CLI

`scripts/nexora.py` (Python standard library only). Put it on the PATH, for example
`ln -s "$PWD/scripts/nexora.py" ~/.local/bin/nexora`.

| Command | Does |
|---|---|
| `nexora register <username>` | Account + workspace you administer + first token, printed once and saved to the profile |
| `nexora login [--token-stdin]` | Store an existing token (hidden prompt) after checking it with `whoami` |
| `nexora logout` | Revoke this token on the server and delete it locally |
| `nexora whoami` | Account, role, platform-owner flag, workspace and memberships |
| `nexora token create [--name] [--days] [--scope full\|read]` | New personal token, printed once |
| `nexora token list` / `revoke ID` / `rotate ID` | Manage your own tokens (never anyone else's) |
| `nexora github connect` | GitHub device flow: enter the shown code at github.com/login/device with **your** GitHub account |
| `nexora github connect --token-stdin` | Link a GitHub personal access token instead |
| `nexora github status` / `disconnect` | Show or remove your GitHub link |
| `nexora workspace list` / `use ID` | List or switch workspaces you belong to |

Credentials are stored in `~/.config/nexora/config.json` with mode 0600. `NEXORA_URL`, `NEXORA_TOKEN` and
`NEXORA_PROFILE` override it (for CI).

## API

| Route | Who | Notes |
|---|---|---|
| `POST /api/auth/register` | anyone | The only anonymous write. Rate-limited per address, capped by `REGISTRATION_MAX_USERS`, can be closed with `REGISTRATION_OPEN=false` |
| `GET /api/auth/whoami` | signed in | |
| `POST /api/auth/tokens`, `GET /api/auth/tokens`, `DELETE /api/auth/tokens/{id}`, `POST /api/auth/tokens/{id}/rotate`, `POST /api/auth/logout` | signed in | Own tokens only; read-only tokens cannot create or rotate |
| `POST /api/github/account/device`, `POST /api/github/account/device/poll` | signed in | Device flow with the public client ID of the "NEXORA STUDIO" OAuth App; the device code never leaves the server |

Only these account routes are published on the public URL (Caddy, `deploy/gcp/vm_startup.sh`); the rest of
the API stays internal and is used through Studio, as before.

## Security model

- **Tokens:** `nxr_` + 32 random bytes. Only the SHA-256 is stored; the value is shown once. Default lifetime
  90 days (max 365), `full` or `read` scope, revocable and rotatable; revocation is effective on the next
  request.
- **Two role axes.** The legacy `role` (viewer / developer / operator) is the *platform* capability and
  `operator` stays with the owner and the operators in `ACCESS_USERS_JSON`. `workspace_role` (admin /
  developer / viewer) applies inside a workspace. A registered developer is admin of their own workspace and a
  platform `developer`, so no existing operator check widens. Approving source, releases, rollbacks,
  deliveries and self-healing redeploys is operator-only (separation of duties, `docs/ACCESS_GUIDE.md` §7), so
  a workspace account cannot approve its own source.
- **Workspace isolation is enforced in the data layer.** Every ORM query on a tenant model (projects,
  generation jobs and plans) is filtered to the caller's workspace (`backend/core/database.py`), including
  look-ups by id, and new rows are stamped with it. Anonymous callers see no projects. Background workers run
  unscoped and act on rows already stamped.
- **Deny by default for workspace accounts.** They may call the workspace API (accounts, projects,
  generation, review, their GitHub link and repositories). Platform operations (the shared release target,
  backups, audit, self-healing, research settings, platform pipelines, GitOps) answer 403 until Phase 2.
- **GitHub.** Every GitHub action of a workspace account uses its own linked account; there is no fallback to
  the platform's GitHub token or repository, and legacy connections without an owner (which use the platform
  credential) are visible only to platform identities.

## Tests

`tests/test_multi_tenant.py`: registration and token-once, owner access unchanged, isolation in both directions
(list, get by id, bundle, review, edit, delete, anonymous), platform operations refused, revoke / rotate / expiry
/ logout, cross-user token management refused, read-only scope, registration guards, no GitHub fallback,
device flow bound to its user and never using a client secret, migration of an existing database, and the
published API surface. Removing the data-layer filter or the GitHub guard makes the corresponding tests fail.

## Live verification (1 Dec, build `ac588de2`)

Over the public URL with the CLI: owner sign-in on a laptop profile, developer self-registration (own workspace,
admin), token create / list / revoke, GitHub device flow start, sign-out revoking the token (then 401). Inside the
VM with both tokens: projects isolated in both directions (404 by id), platform routes 403 for the developer,
anonymous callers see no projects. Not verified live: completing a GitHub device authorization (needs a person
to approve on github.com) and the browser Account page with real users.

## Phase 2 (not done yet)

- A namespace per workspace with RBAC, service account, ResourceQuota, LimitRange, NetworkPolicy, secrets,
  its own release target, rollback history and deployment lease, so developers can deploy.
- Workspace scoping for diagnoses, incidents, pipeline runs, deployments and audit records; per-workspace
  ChromaDB collections; Prometheus/Grafana views limited to a workspace's namespace.
- Browser "Sign in with GitHub" (needs the OAuth client secret in Secret Manager), API rate limiting beyond
  registration, concurrent generation limits per workspace, cleanup of abandoned workspaces.
