"""Operations guarantees: every commit is tested, backups leave the VM and are proven restorable,
logs leave the VM, and host/cluster add-ons stay pinned and least-privileged."""
from pathlib import Path
import subprocess

import yaml

ROOT = Path(__file__).resolve().parents[1]


def docs(path):
    return [d for d in yaml.safe_load_all((ROOT / path).read_text()) if d]


def test_ci_runs_on_every_commit_and_publishes_only_from_main():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    assert workflow["on"]["push"]["branches"] == ["**"]
    assert workflow["jobs"]["publish"]["if"] == "github.event_name == 'push' && github.ref == 'refs/heads/main'"


def test_backup_is_copied_off_vm_and_restore_tested():
    script = (ROOT / "deploy/gcp/backup.sh").read_text()
    subprocess.run(["bash", "-n", str(ROOT / "deploy/gcp/backup.sh")], check=True)
    # Upload, download the uploaded copy again, then checksum + integrity + restore it.
    assert script.index("upload \"$work/nexora.sqlite\"") < script.index("download nexora.sqlite") < script.index("PRAGMA integrity_check")
    assert script.count("sha256sum -c") == 2
    assert "ADMIN_TOKEN" in script and "$ADMIN_TOKEN" not in script.replace('os.environ["ADMIN_TOKEN"]', "")
    timer = (ROOT / "deploy/gcp/nexora-backup.timer").read_text()
    assert "Persistent=true" in timer and "01:30:00 Asia/Kolkata" in timer
    deploy = (ROOT / "deploy/gcp/deploy_on_vm.sh").read_text()
    assert "nexora-backup.timer" in deploy
    setup = (ROOT / "deploy/gcp/setup_project.sh").read_text()
    assert "--public-access-prevention" in setup and '"age":30' in setup


def test_log_shipper_is_pinned_read_only_and_credential_free():
    config, daemonset = docs("kubernetes/monitoring/logging.yaml")
    assert "stackdriver" in config["data"]["fluent-bit.conf"]
    spec = daemonset["spec"]["template"]["spec"]
    container = spec["containers"][0]
    assert "@sha256:" in container["image"]
    assert spec["automountServiceAccountToken"] is False
    security = container["securityContext"]
    assert security["readOnlyRootFilesystem"] and security["capabilities"]["drop"] == ["ALL"]
    assert not security["allowPrivilegeEscalation"]
    assert all(m.get("readOnly") for m in container["volumeMounts"] if m["name"] in {"containers", "pods", "config"})
    assert "logging.yaml" in (ROOT / "deploy/gcp/deploy_on_vm.sh").read_text()
