"""Read-only Terraform plan against the live project, for CI.

Runs init (remote state, committed lock file) and `plan -lock=false` in the pinned Terraform image with a
short-lived access token from GitHub's OIDC federation; the identity can read, never write. Prints and
records only resource addresses and actions - never attribute values. Fails when the plan would delete or
replace anything (destructive changes are never applied from code review alone); additions and in-place
updates are reported for the reviewer.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

IMAGE = ("docker.io/hashicorp/terraform:1.14.3@sha256:"
         "20056ea0d2706f2a944e202befa8a558dbcc5798da0b64f884b2647aab82a4ef")
PASS_ENV = ["GOOGLE_OAUTH_ACCESS_TOKEN", "TF_VAR_github_app_installation_id",
            "TF_VAR_github_oauth_token_secret_version", "TF_VAR_billing_account"]


SCRIPT = ("terraform init -lockfile=readonly -input=false >/dev/null && "
          "terraform plan -lock=false -input=false -no-color -out=/tmp/tf/ci.tfplan >/dev/null && "
          "terraform show -json /tmp/tf/ci.tfplan")


def plan_json():
    """The plan as JSON (stdout); plan text never reaches the log, errors go to stderr."""
    env = [item for name in PASS_ENV if os.environ.get(name) for item in ("-e", name)]
    command = ["docker", "run", "--rm", *env, "-e", "TF_DATA_DIR=/tmp/tf", "-e", "TF_IN_AUTOMATION=1",
               "-v", f"{Path.cwd() / 'deploy'}:/deploy:ro", "-w", "/deploy/terraform", "--entrypoint", "sh", IMAGE,
               "-c", SCRIPT]
    return json.loads(subprocess.run(command, check=True, text=True, stdout=subprocess.PIPE, timeout=600).stdout)


def summarize(plan):
    """{"create": [...], "update": [...], "delete": [...], "replace": [...]} of resource addresses."""
    groups = {"create": [], "update": [], "delete": [], "replace": []}
    for change in plan.get("resource_changes", []):
        actions = change["change"]["actions"]
        if actions == ["create"]:
            groups["create"].append(change["address"])
        elif actions == ["update"]:
            groups["update"].append(change["address"])
        elif actions == ["delete"]:
            groups["delete"].append(change["address"])
        elif sorted(actions) == ["create", "delete"]:
            groups["replace"].append(change["address"])
    return groups


def main():
    if not os.environ.get("GOOGLE_OAUTH_ACCESS_TOKEN"):
        print("No federated credential: the read-only plan cannot run", file=sys.stderr)
        return 1
    groups = summarize(plan_json())
    Path(".ci-evidence").mkdir(exist_ok=True)
    Path(".ci-evidence/terraform-plan.json").write_text(json.dumps(groups, indent=2))
    lines = ["### Terraform plan (read-only, live project)", ""]
    if not any(groups.values()):
        lines.append("No changes: the code and the cloud agree.")
    for action, addresses in groups.items():
        lines += [f"- **{action}**: `{address}`" for address in addresses]
    report = "\n".join(lines)
    print(report)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
            summary.write(report + "\n")
    destructive = groups["delete"] + groups["replace"]
    if destructive:
        print("Destructive changes planned; refusing: " + ", ".join(destructive), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
