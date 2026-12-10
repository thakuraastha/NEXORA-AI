"""F5-6: the infrastructure recovery runbook stays true to deploy/terraform and deploy/gcp."""
import re

from backend.core.config import ROOT

RUNBOOK = ROOT / "docs/TERRAFORM_RECOVERY_RUNBOOK.md"
TERRAFORM = ROOT / "deploy/terraform"


def text():
    return RUNBOOK.read_text()


def addresses(source):
    """Resource addresses (type.name) that import blocks target, without for_each keys."""
    return {re.sub(r"\[.*$", "", target) for target in re.findall(r"^\s*to\s*=\s*([\w.\[\]\"-]+)", source, re.M)}


def test_runbook_is_linked_from_the_deployment_guide_and_readme():
    assert RUNBOOK.exists()
    assert "(TERRAFORM_RECOVERY_RUNBOOK.md)" in (ROOT / "docs/GOOGLE_CLOUD_DEPLOYMENT.md").read_text()
    assert "(docs/TERRAFORM_RECOVERY_RUNBOOK.md)" in (ROOT / "README.md").read_text()


def test_every_managed_resource_can_be_adopted_again_after_state_loss():
    managed = set(re.findall(r'^resource "([\w]+)" "([\w]+)"', (TERRAFORM / "main.tf").read_text(), re.M))
    managed = {f"{kind}.{name}" for kind, name in managed}
    imported = addresses((TERRAFORM / "imports.tf").read_text())
    block = re.search(r"```hcl\n(.*?)```", text(), re.S).group(1)
    recovery = addresses(block)
    # The runbook imports only what imports.tf lacks (sts is the one API added after the original import).
    assert recovery - {"google_project_service.apis"} <= managed - imported
    assert 'google_project_service.apis["sts.googleapis.com"]' in block
    assert 'setsubtract(toset(local.apis), ["sts.googleapis.com"])' in (TERRAFORM / "imports.tf").read_text()
    assert managed <= imported | recovery, sorted(managed - imported - recovery)
    for address in sorted(managed - imported):
        assert address in text(), f"{address} is not named in the state-loss steps"


def test_state_backend_and_pinned_versions_match_the_code():
    versions = (TERRAFORM / "versions.tf").read_text()
    bucket = re.search(r'bucket\s*=\s*"([^"]+)"', versions).group(1)
    prefix = re.search(r'prefix\s*=\s*"([^"]+)"', versions).group(1)
    assert f"`{bucket}`" in text() and f"`{prefix}`" in text() and f"{prefix}/default.tfstate" in text()
    bootstrap = (TERRAFORM / "bootstrap.sh").read_text()
    assert "--versioning" in bootstrap and "--public-access-prevention" in bootstrap  # what the runbook states
    startup = (ROOT / "deploy/gcp/vm_startup.sh").read_text()
    k3s = re.search(r"INSTALL_K3S_VERSION=(\S+)", startup).group(1)
    helm = re.search(r"version=(v[\d.]+)", startup).group(1)
    assert f"`{k3s}`" in text() and f"`{helm}`" in text()
    imports = (TERRAFORM / "imports.tf").read_text()
    for prefix_id in re.findall(r"`(\w{8})-\.\.\.`", text()):
        assert prefix_id in imports
    assert re.search(r'OnCalendar=\*-\*-\* 01:30:00 Asia/Kolkata', (ROOT / "deploy/gcp/nexora-backup.timer").read_text())
    assert "01:30 IST" in text()


def test_every_referenced_repository_path_exists():
    paths = set(re.findall(r"`((?:deploy|scripts|docs|kubernetes)/[\w./-]+)`", text()))
    # The temporary import file of section 4.3 is created during a recovery and never committed.
    assert "deploy/terraform/recovery_imports.tf" in paths and "do not commit it" in text()
    paths.discard("deploy/terraform/recovery_imports.tf")
    assert paths
    for path in paths:
        assert (ROOT / path).exists(), path


def test_untested_steps_are_marked_and_the_approval_rule_is_explicit():
    body = text()
    for heading in ["### 4.1", "### 4.2", "### 4.3", "### 4.4", "### 5.3"]:
        line = next(line for line in body.splitlines() if line.startswith(heading))
        assert "[never run live" in line, line
    assert "No recovery in this runbook has ever been carried out live" in body
    # Applies only from a saved, approved plan; never auto-approved, never destroyed, never from CI.
    commands = "\n".join(re.findall(r"```sh\n(.*?)```", body, re.S))
    applies = re.findall(r"terraform apply[^\n]*", commands)
    assert applies and all('"$PLAN"' in a for a in applies), applies
    assert "-auto-approve" in body and "Never use" in body and "terraform destroy" in body
    assert "scripts/ci/terraform_plan.py" in body and "summarize" in body
    # Plan files stay out of the checkout: .gitignore does not cover them.
    assert ".tfplan" not in (ROOT / ".gitignore").read_text() and "$HOME/nexora-recovery.tfplan" in body
    # No credential is printed: tokens only flow from the metadata server straight into curl.
    assert "print-access-token)" in body and "echo $(token)" not in body and "secrets versions access" not in body
