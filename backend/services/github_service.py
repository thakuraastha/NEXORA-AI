import base64
import json
import subprocess
import httpx
from fastapi import HTTPException
from backend.core.config import ROOT, settings
from backend.core.security import content_hash


API_HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}


def checked(response):
    if response.is_error:
        try:
            message = response.json().get("message", "request failed")
        except (ValueError, AttributeError):
            message = "request failed"
        raise HTTPException(502, f"GitHub API returned {response.status_code}: {message}")
    try:
        return response.json() if response.content else {}
    except ValueError as exc:
        raise HTTPException(502, "GitHub returned an invalid JSON response") from exc


class GitHubAccountClient:
    """Account-level calls (/user, /user/repos) made with one person's own token."""

    def __init__(self, token):
        self.headers = {"Authorization": "Bearer " + token, **API_HEADERS}

    def request(self, method, path, **kwargs):
        from backend.core.telemetry import operation

        with operation("github"):
            try:
                with httpx.Client(base_url="https://api.github.com/", headers=self.headers, timeout=30) as session:
                    response = session.request(method, path, **kwargs)
            except httpx.HTTPError as exc:
                raise HTTPException(502, "GitHub could not be reached; check the network and retry") from exc
            return checked(response), response.headers

    def user(self):
        return self.request("GET", "user")

    def repositories(self):
        result, _ = self.request(
            "GET",
            "user/repos",
            params={"per_page": 100, "sort": "updated", "affiliation": "owner,collaborator,organization_member"},
        )
        return result

    def create_repository(self, name, private, description=""):
        result, _ = self.request(
            "POST",
            "user/repos",
            # auto_init creates the default branch, which review-branch publishing needs.
            json={"name": name, "private": private, "description": description, "auto_init": True},
        )
        return result


class GitHubService:
    def __init__(self, repository=None, token=None):
        cfg = settings()
        token = token or cfg.github_token
        if not token and cfg.github_auth_mode == "cli":
            try:
                token = subprocess.run(
                    ["gh", "auth", "token"], capture_output=True, text=True, check=True, timeout=10
                ).stdout.strip()
            except (OSError, subprocess.SubprocessError) as exc:
                raise HTTPException(503, "GitHub CLI login unavailable") from exc
        if not token or not (repository or cfg.github_repository):
            raise HTTPException(503, "Configure GITHUB_TOKEN (or explicit GITHUB_AUTH_MODE=cli) and GITHUB_REPOSITORY")
        self.external_repository = bool(repository and repository.lower() != cfg.github_repository.lower())
        self.repo = repository or cfg.github_repository
        self.base_url = f"https://api.github.com/repos/{self.repo}/"
        self.headers = {"Authorization": "Bearer " + token, **API_HEADERS}

    def request(self, method, path, **kwargs):
        from backend.core.telemetry import operation, request_id, traceparent

        with operation("github"):
            try:
                with httpx.Client(base_url=self.base_url, headers=self.headers, timeout=30) as session:
                    response = session.request(
                        method,
                        self.base_url.rstrip("/") if not path else path,
                        headers={
                            "X-Request-ID": request_id.get(),
                            "traceparent": traceparent(),
                        },
                        **kwargs,
                    )
            except httpx.HTTPError as exc:
                raise HTTPException(502, "GitHub could not be reached; check network access") from exc
            return checked(response)

    def runs(self):
        from backend.services.ci_runs import classify

        runs = self.request("GET", "actions/runs", params={"per_page": 20})["workflow_runs"]
        return classify(runs, lambda run_id: self.request("GET", f"actions/runs/{run_id}/jobs"))

    def commit_checks(self, branch="main"):
        """Check runs of the recent commits of ``branch``, shared by the CI views (60 s snapshot)."""
        from backend.services.ci_runs import SNAPSHOTS, commit_checks

        return SNAPSHOTS.get(("checks", self.repo, branch), lambda: commit_checks(self.request, branch))

    def cloud_builds(self, branch="main"):
        from backend.services.ci_runs import cloud_builds

        return cloud_builds(self.commit_checks(branch), branch)

    def verified_ci(self, branch="main"):
        from backend.services.ci_runs import never_started, verified_ci

        def executed(job_id):
            return not never_started({"jobs": [self.request("GET", f"actions/jobs/{job_id}")]})

        return verified_ci(self.commit_checks(branch), executed, branch)

    def normalize(self, run):
        trusted = (
            run.get("event") == "push"
            and run.get("head_branch") == "main"
            and run.get("conclusion") == "success"
            and run.get("name") == "NEXORA CI"
            and (run.get("head_repository") or {}).get("full_name", "").lower() == self.repo.lower()
        )
        return {
            "run_id": run["id"],
            "workflow": run["name"],
            "commit_sha": run["head_sha"],
            "branch": run["head_branch"],
            "status": run["status"],
            "conclusion": run.get("conclusion"),
            "detail": run.get("detail"),
            "url": run["html_url"],
            "image_reference": f"ghcr.io/{self.repo.lower()}:{run['head_sha']}" if trusted else None,
            "test_result": "Inspect job steps; no inferred test result",
            "deployment_status": "Read from Kubernetes dashboard",
        }

    def verify_image(self, image):
        prefix = f"ghcr.io/{self.repo.lower()}:"
        if not image.startswith(prefix):
            raise HTTPException(409, "Image must belong to the configured repository")
        sha = image.removeprefix(prefix)
        runs = self.request(
            "GET",
            "actions/workflows/ci.yml/runs",
            params={"head_sha": sha, "branch": "main", "event": "push", "status": "success", "per_page": 20},
        )["workflow_runs"]
        if not any(
            r["head_sha"] == sha
            and r.get("path") == ".github/workflows/ci.yml"
            and self.normalize(r)["image_reference"] == image
            for r in runs
        ):
            raise HTTPException(409, "No successful trusted main CI publication for this exact image")

    def publish(self, project, body):
        if (
            not project.files
            or project.approved_hash != content_hash(project.files)
            or body.content_hash != project.approved_hash
        ):
            raise HTTPException(409, "Approve the exact current content before publishing")
        base = self.request("GET", "git/ref/heads/main")["object"]["sha"]
        tree_sha = self.request("GET", f"git/commits/{base}")["tree"]["sha"]
        existing_tree = self.request("GET", f"git/trees/{tree_sha}", params={"recursive": 1})["tree"]
        is_platform = any(entry["path"] == "backend/main.py" for entry in existing_tree)
        if is_platform or self.external_repository:
            prefix = f"generated_projects/{project.name}/"
            files = {prefix + path: source for path, source in project.files.items()}
            if is_platform:
                files[".nexora/project.json"] = json.dumps(
                    {"path": prefix.rstrip("/"), "project_name": project.name, "project_id": project.id}
                )
        else:
            files = dict(project.files)
            # Trusted infrastructure is copied only to standalone app repositories.
            for name in [
                ".github/workflows/ci.yml",
                ".github/workflows/deploy.yml",
                "scripts/ast_check.py",
                "scripts/app_root.py",
                "scripts/container_smoke.py",
                "scripts/ci/run.py",
                "scripts/ci/security_control.py",
                "scripts/ci/inspect_published_image.py",
                "scripts/ci/verify_containers.sh",
                "requirements-ci.lock",
                "security-policy.env",
                "scripts/release.py",
                "scripts/verify_rollout.sh",
                "scripts/rollback.sh",
                "kubernetes/deployment.yaml",
                "kubernetes/service.yaml",
            ]:
                files[name] = (ROOT / name).read_text()
        entries = []
        for path, source in files.items():
            blob = self.request(
                "POST", "git/blobs", json={"content": base64.b64encode(source.encode()).decode(), "encoding": "base64"}
            )
            entries.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        tree = self.request("POST", "git/trees", json={"base_tree": tree_sha, "tree": entries})
        commit = self.request(
            "POST",
            "git/commits",
            json={"message": f"NEXORA AI: reviewed {project.name}", "tree": tree["sha"], "parents": [base]},
        )
        self.request("POST", "git/refs", json={"ref": "refs/heads/" + body.branch, "sha": commit["sha"]})
        pr = self.request(
            "POST",
            "pulls",
            json={
                "title": f"NEXORA AI: {project.name}",
                "head": body.branch,
                "base": "main",
                "body": "Reviewed generated source. CI must pass before merge. In-memory CRUD templates are demonstration apps.",
            },
        )
        return {"pull_request_url": pr["html_url"], "commit_sha": commit["sha"], "branch": body.branch}
