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


def test_admission_policies_cover_every_workload_kind_and_have_negative_controls():
    (policy,) = docs("kubernetes/security/kyverno-policies.yaml")
    assert policy["kind"] == "ValidatingPolicy" and policy["spec"]["validationActions"] == ["Deny"]
    assert policy["spec"]["failurePolicy"] == "Fail"
    namespaces = policy["spec"]["matchConstraints"]["namespaceSelector"]["matchExpressions"][0]["values"]
    assert set(namespaces) == {"nexora", "nexora-validation", "nexora-chaos", "nexora-delivery"}
    assert set(policy["spec"]["autogen"]["podControllers"]["controllers"]) >= {"deployments", "jobs", "statefulsets"}
    messages = " ".join(v["message"] for v in policy["spec"]["validations"])
    for concern in ["digest", "hostPath", "privileged", "capabilities", "non-root", "limits", "secretKeyRef"]:
        assert concern in messages, concern
    fixtures = {p.stem for p in (ROOT / "kubernetes/security/tests").glob("violates-*.yaml")}
    assert len(fixtures) >= 9
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    assert "scripts/ci/policy_check.py" in workflow and " config --skip-version-check --severity HIGH,CRITICAL --exit-code 1" in workflow
    deploy = (ROOT / "deploy/gcp/deploy_on_vm.sh").read_text()
    assert deploy.index("kyverno-policies.yaml") < deploy.index("kubernetes/platform/platform.yaml")


def test_platform_pods_have_read_only_root_filesystems():
    for path, names in [("kubernetes/platform/platform.yaml", {"api", "ui"}), ("kubernetes/platform/ollama.yaml", {"ollama"})]:
        for doc in docs(path):
            if doc.get("kind") != "Deployment":
                continue
            spec = doc["spec"]["template"]["spec"]
            for container in spec["containers"]:
                if container["name"] in names:
                    assert container["securityContext"]["readOnlyRootFilesystem"] is True
                    assert any(m["mountPath"] == "/tmp" for m in container["volumeMounts"])


def test_chaos_lab_is_isolated_and_self_healing_is_least_privileged():
    lab = {(d["kind"], d["metadata"]["name"], d["metadata"].get("namespace")): d for d in docs("kubernetes/chaos/lab.yaml")}
    namespace = lab[("Namespace", "nexora-chaos", None)]
    assert namespace["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == "restricted"
    assert lab[("NetworkPolicy", "no-egress", "nexora-chaos")]["spec"]["policyTypes"] == ["Egress"]
    assert ("ResourceQuota", "chaos-budget", "nexora-chaos") in lab
    # The backend may patch Deployments only in the lab; it may only create/delete clones in validation.
    healing = lab[("Role", "self-healing", "nexora-chaos")]["rules"]
    assert {"patch"} <= set(healing[0]["verbs"]) and "delete" not in healing[0]["verbs"]
    assert all("secrets" not in rule["resources"] for rule in healing)
    validation = lab[("Role", "healing-validation", "nexora-validation")]["rules"]
    assert "patch" not in validation[0]["verbs"] and "secrets" not in validation[1]["resources"]
    route = lab[("AlertmanagerConfig", "nexora-self-healing", "nexora-chaos")]["spec"]
    webhook = route["receivers"][0]["webhookConfigs"][0]
    assert webhook["url"].endswith("/api/healing/alerts")
    assert webhook["httpConfig"]["authorization"]["credentials"] == {"name": "nexora-healing-webhook", "key": "token"}
    rules = lab[("PrometheusRule", "nexora-self-healing", "monitoring")]["spec"]["groups"][0]["rules"]
    assert all(r["labels"]["healing"] == "true" and 'namespace="nexora-chaos"' in r["expr"] for r in rules)
    deploy = (ROOT / "deploy/gcp/deploy_on_vm.sh").read_text()
    assert 'sed "s|VALIDATION_IMAGE|$VALIDATION_IMAGE|g" "$SRC/kubernetes/chaos/lab.yaml"' in deploy
    assert "--patch-file /dev/stdin" in deploy and "HEALING_NAMESPACES=nexora-chaos" in deploy
    # The token is generated and moved on stdin only, never as a command-line argument.
    assert "--from-literal=token" not in deploy and "HEALING_WEBHOOK_TOKEN=" not in deploy


def test_chaos_runner_always_restores_the_baseline():
    source = (ROOT / "scripts/chaos_lab.py").read_text()
    assert "finally:\n                set_template(baseline)" in source
    assert 'NAMESPACE, NAME = "nexora-chaos", "chaos-shop"' in source


def test_infrastructure_is_code_without_secret_values():
    import re

    terraform = ROOT / "deploy/terraform"
    code = "".join(p.read_text() for p in terraform.glob("*.tf"))
    assert (terraform / ".terraform.lock.hcl").exists(), "provider versions and hashes are pinned"
    assert "google_secret_manager_secret_version" not in code, "secret values never enter Terraform state"
    for resource in ["google_compute_instance", "google_compute_firewall", "google_compute_address",
                     "google_compute_resource_policy", "google_storage_bucket", "google_artifact_registry_repository",
                     "google_cloudbuild_trigger", "google_service_account", "google_secret_manager_secret"]:
        assert f'resource "{resource}"' in code, resource
    imports = (terraform / "imports.tf").read_text()
    for name in re.findall(r'resource "(google_[a-z0-9_]+)" "([a-z_]+)"', code):
        assert ".".join(name) in imports, f"{'.'.join(name)} is not adopted from the live project"
    assert 'backend "gcs"' in code and "public_access_prevention    = \"enforced\"" in code
    ignored = (ROOT / ".gitignore").read_text()
    assert "deploy/terraform/terraform.tfvars" in ignored and "deploy/terraform/*.tfstate*" in ignored
    assert "terraform validate" in (ROOT / ".github/workflows/ci.yml").read_text()


def test_progressive_delivery_promotes_only_on_healthy_metrics():
    docs_ = {d["kind"]: d for d in docs("kubernetes/delivery/canary.yaml")}
    steps = docs_["Rollout"]["spec"]["strategy"]["canary"]["steps"]
    weights = [s["setWeight"] for s in steps if "setWeight" in s]
    assert weights == [20, 60] and sum("analysis" in s for s in steps) == 2
    metrics = {m["name"]: m for m in docs_["AnalysisTemplate"]["spec"]["metrics"]}
    assert metrics["success-rate"]["successCondition"] == "len(result) > 0 && result[0] >= 0.99"
    assert metrics["p95-latency"]["successCondition"] == "len(result) > 0 && result[0] < 0.3"
    assert all(m["failureLimit"] == 0 for m in metrics.values())
    assert docs_["PodMonitor"]["spec"]["podTargetLabels"] == ["rollouts-pod-template-hash"]
    deploy = (ROOT / "deploy/gcp/deploy_on_vm.sh").read_text()
    assert "argo/argo-rollouts" in deploy and "kubernetes/delivery/canary.yaml" in deploy
