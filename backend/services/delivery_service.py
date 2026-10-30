"""GitHub delivery requests; all cluster writes require a separate local approval."""

import re
from fastapi import HTTPException

TASK = "nexora-local-release"
ENVIRONMENT = "minikube-local"


def candidate(gh, delivery):
    payload = delivery.get("payload") or {}
    sha = delivery.get("sha", "")
    if (
        delivery.get("task") != TASK
        or delivery.get("environment") != ENVIRONMENT
        or delivery.get("creator", {}).get("login") != "github-actions[bot]"
        or not re.fullmatch(r"[a-f0-9]{40}", sha)
        or not isinstance(payload, dict)
        or payload.get("approval_mode") != "local"
        or payload.get("repository") != gh.repo
        or payload.get("sha") != sha
        or type(payload.get("ci_run_id")) is not int
        or type(payload.get("cd_run_id")) is not int
    ):
        raise HTTPException(409, "Delivery request has invalid provenance")
    statuses = gh.request("GET", f"deployments/{delivery['id']}/statuses", params={"per_page": 1})
    state = statuses[0]["state"] if statuses else "unknown"
    return {
        "delivery_id": delivery["id"],
        "commit_sha": sha,
        "image": f"ghcr.io/{gh.repo.lower()}:{sha}",
        "state": state,
        "ci_run_id": payload["ci_run_id"],
        "cd_run_id": payload["cd_run_id"],
        "ci_url": f"https://github.com/{gh.repo}/actions/runs/{payload['ci_run_id']}",
        "cd_url": f"https://github.com/{gh.repo}/actions/runs/{payload['cd_run_id']}",
        "created_at": delivery.get("created_at"),
    }


def verify_delivery(gh, delivery_id, expected_sha):
    item = candidate(gh, gh.request("GET", f"deployments/{delivery_id}"))
    if item["commit_sha"] != expected_sha or item["state"] != "pending":
        raise HTTPException(409, "This exact delivery is no longer awaiting approval; refresh before retrying")
    for run_id, path, event in [
        (item["ci_run_id"], ".github/workflows/ci.yml", "push"),
        (item["cd_run_id"], ".github/workflows/deploy.yml", "workflow_run"),
    ]:
        run = gh.request("GET", f"actions/runs/{run_id}")
        if not (
            run.get("status") == "completed"
            and run.get("conclusion") == "success"
            and run.get("path") == path
            and run.get("event") == event
            and run.get("head_branch") == "main"
            and run.get("head_repository", {}).get("full_name") == gh.repo
            and run.get("repository", {}).get("full_name") == gh.repo
            and run.get("head_sha") == expected_sha
        ):
            raise HTTPException(409, "Delivery requires completed trusted CI and CD preparation for this exact SHA")
    gh.verify_image(item["image"])
    return item


def report(gh, delivery_id, state, description):
    return gh.request(
        "POST",
        f"deployments/{delivery_id}/statuses",
        json={
            "state": state,
            "description": description[:140],
            "auto_inactive": False,
        },
    )
