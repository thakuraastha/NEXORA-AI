# Workspace and private GitHub access

NEXORA uses separate credentials for separate systems. None of the actual secret
values are included in this guide.

| Credential | Enter or store it here | What it permits |
| --- | --- | --- |
| NEXORA workspace token | Sidebar → Workspace access | NEXORA source approvals and actions allowed by its workspace role |
| GitHub personal access token (PAT) | GitHub workspace → Connect a private GitHub repository, or backend configuration | Access to the repositories and API permissions granted on GitHub |
| GHCR pull credential | Kubernetes `ghcr-pull` Secret | Pulling private application images; this is separate from reading source |
| Grafana administrator login | Grafana login page | Dashboard access and Grafana administration |
| Kubernetes kubeconfig/service account | Local operator tools or in-cluster service account | Kubernetes API permissions; never paste it into a prompt or a token field |

## 1. Open NEXORA and unlock workspace access

The active application runs inside Kubernetes. From the repository directory:

```sh
.venv/bin/python -m scripts.kubernetes_runtime start
```

Open http://127.0.0.1:8501. Expand **Workspace access** in the sidebar, enter the
workspace token, and click **Check workspace access**. The interface displays the
verified actor and role. This token is not a GitHub token.

For this local installation, an operator can copy the existing workspace token to
the macOS clipboard without printing it:

```sh
kubectl --kubeconfig=data/k3s-kubeconfig -n nexora get secret nexora-settings \
  -o jsonpath='{.data.ADMIN_TOKEN}' | base64 --decode | pbcopy
```

Paste it into the password field. This command reads the live Kubernetes Secret.
Changing a host `.env` file alone does not change the already deployed pod.
Workspace roles can be configured through `ACCESS_USERS_JSON`: viewers read,
developers review source, and operators perform deployment/recovery/backup actions.
The legacy `ADMIN_TOKEN` maps to the local operator. This is a local workspace trust
model, not a complete multi-tenant identity provider.

If access fails, check that the token has no surrounding quotes or newline, the
Kubernetes backend is healthy, and the actor has the required role. A new browser
session may require entering the token again.

## 2. Connect a private GitHub repository

Open **GitHub workspace**, or **Code review → GitHub changes**.

1. Expand **Connect a private GitHub repository**.
2. Enter `https://github.com/OWNER/REPOSITORY` or `OWNER/REPOSITORY`.
3. Select **Use the GitHub credential already configured in this workspace** if
   that credential already has access. Leave the PAT field empty in this mode.
4. Otherwise clear that checkbox and enter your GitHub PAT in its password field.
5. Click **Verify and connect repository**. A connection is saved only after
   GitHub confirms repository access.
6. Select the named connection, load its branch snapshot, choose a file and read it.
   The exact commit is displayed beside the source.

Private repository URLs do not themselves grant access. A 404/403 can mean an
incorrect URL, insufficient repository selection or permissions, expiry, organization
approval, or SSO requirements. A token also cannot grant privileges that its owner
lacks. Supported repository connections use github.com; arbitrary network endpoints
and credential-bearing URLs are rejected.

GitHub recommends fine-grained PATs where supported. Create one in GitHub's
**Settings → Developer settings → Personal access tokens → Fine-grained tokens**.
Select the resource owner and only the required repositories. For source browsing,
use Contents read access. For branch commits and PR creation, grant Contents read
and write and Pull requests read and write. Actions read access is relevant when
reading workflow runs. Organization approval may be required.
[GitHub's PAT documentation](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens)
explains the current permissions and limitations.

A submitted PAT is sent only to the configured backend and GitHub for this
connection. NEXORA stores it in the named Kubernetes Secret
`nexora-github-connections`, rather than project files or SQLite. List/readback APIs
never return the PAT. Kubernetes Secret base64 encoding is not encryption; protect
the local cluster and its administrator access. Database backups retain connection
references, not a replacement for the Kubernetes credential store.

## 3. Change private source after human approval

1. Load the repository branch snapshot and read a source file.
2. Edit its complete proposed replacement, or ask the local model to prepare a
   suggestion. A model suggestion is a draft and does not modify GitHub.
3. Click **Prepare exact diff for human review**. The backend checks the base SHA,
   Python syntax where applicable, bounded source and possible newly introduced
   credentials. The proposal records the before/after content and base commit.
4. Review the displayed diff. The UI labels remote runtime/tests as unexecuted;
   a syntax check is not a claim that the remote application works.
5. Check the explicit approval checkbox and click **Approve and create pull request**.
6. NEXORA rechecks the remote base and publishes to a new `nexora-change-…` branch.
   It opens a PR and provides its link. It does not push to the default branch or
   merge automatically. Review the repository's CI and merge on GitHub when ready.

Changing the editor requires a new diff. A moved base branch blocks a stale push.
Repeated approval of a published proposal returns the same PR. An interrupted
publication is retained for reconciliation instead of blindly creating another
branch. Credential files and CI workflow edits are excluded from this application
source editor; infrastructure changes need their own review.

For generated projects, select the connection in **Code review → GitHub changes**
and click **Use this repository for this generated project's source PR** before
publication. Existing linked PRs retain their original connection. External
repositories receive generated source under `generated_projects/PROJECT_NAME`;
connecting one does not install or certify a NEXORA-compatible CI/CD pipeline.
Repository source access, PR publication, image publication and deployment are
separate capabilities and approvals.

## 4. Private image pulls are separate

A PAT that reads repository contents may not authenticate to GHCR. GitHub's current
registry instructions distinguish the workflow `GITHUB_TOKEN` from classic PAT
package scopes. Private pulls commonly require `read:packages` and package access;
organization SSO may apply. Keep the Kubernetes pull Secret configured for the
registry identity. Do not paste its Docker configuration into source or the UI.
[GitHub's container registry guide](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry)
is the authority for current registry authentication.

## 5. Grafana and Kubernetes

Grafana uses its own account. An operator can copy the current Helm-installed
administrator password to the macOS clipboard:

```sh
kubectl --kubeconfig=data/k3s-kubeconfig -n monitoring get secret nexora-monitoring-grafana \
  -o jsonpath='{.data.admin-password}' | base64 --decode | pbcopy
```

Open http://127.0.0.1:13000 and use its configured administrator username (normally
`admin`). Do not enter the NEXORA workspace token there. Kubernetes access uses
ignored `data/k3s-kubeconfig` locally and scoped service accounts inside the cluster.
That kubeconfig is not a website login code.

## 6. Expiry, rotation and troubleshooting

- Revoke or rotate PATs through GitHub, then reconnect with the new token. Update
  the selected project connection before publishing a new draft; keep existing PR
  provenance visible. A revoked PAT is not repaired by refreshing a UI page.
- Source read works but PR creation fails: verify Contents write, Pull requests
  write, repository rules and token owner privileges. Read success is not proof of
  write permission.
- PR creation works but deployment is blocked: inspect exact-source runtime
  validation, the merged source SHA, trusted main CI, image access and preflight.
- GitHub in your browser works but NEXORA fails: browser cookies and backend PATs
  are different credentials.
- Loopback UI is unavailable after a pod replacement: restore owned forwards with
  `python -m scripts.kubernetes_runtime start`; if a stale forward remains, stop and
  start that manager. Do not restart the historical native backend as a workaround.
