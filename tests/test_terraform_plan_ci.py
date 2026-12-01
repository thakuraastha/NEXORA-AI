"""Read-only Terraform plan in CI: federated, keyless, value-free output, refuses destructive plans."""
import importlib.util
import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("terraform_plan", ROOT / "scripts/ci/terraform_plan.py")
tp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tp)


def change(address, *actions):
    return {"address": address, "change": {"actions": list(actions), "after": {"secret_data": "never printed"}}}


PLAN = {"resource_changes": [change("a.noop", "no-op"), change("a.new", "create"), change("a.edit", "update"),
                             change("a.gone", "delete"), change("a.swap", "delete", "create"),
                             change("a.swap2", "create", "delete"), change("a.read", "read")]}


def test_plan_is_summarised_by_address_and_action_only():
    assert tp.summarize(PLAN) == {"create": ["a.new"], "update": ["a.edit"], "delete": ["a.gone"],
                                  "replace": ["a.swap", "a.swap2"]}


def test_destructive_plan_fails_and_values_never_reach_the_output(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GOOGLE_OAUTH_ACCESS_TOKEN", "short-lived")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(tp, "plan_json", lambda: PLAN)
    assert tp.main() == 1
    out = capsys.readouterr()
    assert "never printed" not in out.out + out.err and "a.gone" in out.err
    assert json.loads((tmp_path / ".ci-evidence/terraform-plan.json").read_text())["replace"] == ["a.swap", "a.swap2"]
    monkeypatch.setattr(tp, "plan_json", lambda: {"resource_changes": [change("a.new", "create")]})
    assert tp.main() == 0
    monkeypatch.setattr(tp, "plan_json", lambda: {"resource_changes": []})
    assert tp.main() == 0 and "No changes" in capsys.readouterr().out


def test_no_credential_means_no_plan(monkeypatch):
    monkeypatch.delenv("GOOGLE_OAUTH_ACCESS_TOKEN", raising=False)
    assert tp.main() == 1


def test_plan_image_and_mount_are_pinned_and_read_only():
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    assert tp.IMAGE.split("@sha256:")[1] in ci  # the same pinned Terraform as fmt/validate
    assert "-lock=false" in tp.SCRIPT and "apply" not in tp.SCRIPT


def test_ci_job_is_keyless_and_cannot_write():
    job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["terraform-plan"]
    assert job["permissions"] == {"contents": "read", "id-token": "write"}
    auth = next(s for s in job["steps"] if s.get("uses", "").startswith("google-github-actions/auth@"))
    assert len(auth["uses"].split("@")[1]) == 40, "pinned by commit"
    assert auth["with"]["token_format"] == "access_token" and auth["with"]["create_credentials_file"] is False
    assert "pull_request.head.repo.full_name == github.repository" in job["if"]  # no forks


def test_federation_is_limited_to_this_repository_and_a_read_only_identity():
    main = (ROOT / "deploy/terraform/main.tf").read_text()
    block = main[main.index('resource "google_project_iam_member" "tf_plan"'):]
    roles = block[block.index("toset(["):block.index("])")]
    assert "roles/viewer" in roles and "admin" not in roles.lower() and "editor" not in roles.lower()
    assert "attribute_condition = \"assertion.repository == '${var.github_ci_repository}'\"" in main
    assert 'role   = "roles/storage.objectViewer"' in main  # state is read, never locked or written


def test_registry_retention_and_release_approval_are_declared():
    main = (ROOT / "deploy/terraform/main.tf").read_text()
    assert "keep_count            = 10" in main and 'older_than = "604800s"' in main
    trigger = main[main.index('resource "google_cloudbuild_trigger" "deploy"'):]
    assert "approval_required = true" in trigger[:trigger.index("repository_event_config")]
