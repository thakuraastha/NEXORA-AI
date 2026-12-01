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
    assert set(namespaces) == {"nexora", "nexora-validation", "nexora-chaos", "nexora-delivery", "nexora-staging"}
    assert set(policy["spec"]["autogen"]["podControllers"]["controllers"]) >= {"deployments", "jobs", "statefulsets"}
    messages = " ".join(v["message"] for v in policy["spec"]["validations"])
    for concern in ["digest", "hostPath", "privileged", "capabilities", "non-root", "limits", "secretKeyRef"]:
        assert concern in messages, concern
    fixtures = {p.stem for p in (ROOT / "kubernetes/security/tests").glob("violates-*.yaml")}
    assert len(fixtures) >= 9
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    assert "scripts/ci/policy_check.py" in workflow and ' config --skip-version-check --severity "$TRIVY_SEVERITY" --exit-code 1' in workflow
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
    # Post-recovery business checks and verified-release recording go through the Service proxy: without
    # GET on services/proxy every functional check fails and no release is ever recorded as verified.
    proxy = [rule for rule in healing if "services/proxy" in rule["resources"]]
    assert proxy and all(rule["verbs"] == ["get"] for rule in proxy)
    validation = lab[("Role", "healing-validation", "nexora-validation")]["rules"]
    assert "patch" not in validation[0]["verbs"] and "secrets" not in validation[1]["resources"]
    # Routing is global (every alert, severity-routed, with recovery notices), not per namespace.
    assert not [k for k in lab if k[0] == "AlertmanagerConfig"]
    values = yaml.safe_load((ROOT / "monitoring/prometheus/k3s-values.yaml").read_text())["alertmanager"]
    webhook = next(r for r in values["config"]["receivers"] if r["name"] == "nexora")["webhook_configs"][0]
    assert webhook["url"].endswith("/api/alerts") and webhook["send_resolved"] is True
    assert webhook["http_config"]["authorization"]["credentials_file"] == "/etc/alertmanager/secrets/nexora-alert-webhook/token"
    assert values["alertmanagerSpec"]["secrets"] == ["nexora-alert-webhook"]
    rules = lab[("PrometheusRule", "nexora-self-healing", "monitoring")]["spec"]["groups"][0]["rules"]
    assert all(r["labels"]["healing"] == "true" and 'namespace="nexora-chaos"' in r["expr"] for r in rules)
    deploy = (ROOT / "deploy/gcp/deploy_on_vm.sh").read_text()
    assert 'sed "s|VALIDATION_IMAGE|$VALIDATION_IMAGE|g" "$SRC/kubernetes/chaos/lab.yaml"' in deploy
    assert "--patch-file /dev/stdin" in deploy and "HEALING_NAMESPACES=nexora-chaos" in deploy
    assert deploy.index("nexora-alert-webhook") < deploy.index("kube-prometheus-stack"), "token exists before Alertmanager mounts it"
    # The token is generated and moved on stdin only, never as a command-line argument.
    assert "--from-literal=token" not in deploy and "HEALING_WEBHOOK_TOKEN=" not in deploy


def test_chaos_runner_targets_only_the_lab():
    source = (ROOT / "scripts/chaos_lab.py").read_text()
    assert 'NAMESPACE, NAME = "nexora-chaos", "chaos-shop"' in source  # behaviour: tests/test_chaos_lab.py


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
    # Everything that existed before Terraform is adopted by import; only the read-only CI plan identity
    # is created by Terraform itself (it did not exist before).
    created_by_terraform = {
        "google_iam_workload_identity_pool.github", "google_iam_workload_identity_pool_provider.github",
        "google_service_account.tf_plan", "google_service_account_iam_member.tf_plan_federation",
        "google_project_iam_member.tf_plan", "google_storage_bucket_iam_member.tf_plan_state",
        "google_billing_account_iam_member.tf_plan_budget_reader"}
    for name in re.findall(r'resource "(google_[a-z0-9_]+)" "([a-z_]+)"', code):
        if ".".join(name) not in created_by_terraform:
            assert ".".join(name) in imports, f"{'.'.join(name)} is not adopted from the live project"
    assert not [n for n in created_by_terraform if n in imports]
    assert 'backend "gcs"' in code and "public_access_prevention    = \"enforced\"" in code
    ignored = (ROOT / ".gitignore").read_text()
    assert "deploy/terraform/terraform.tfvars" in ignored and "deploy/terraform/*.tfstate*" in ignored
    assert "terraform validate" in (ROOT / ".github/workflows/ci.yml").read_text()


def test_progressive_delivery_promotes_only_on_healthy_metrics():
    docs_ = {d["kind"]: d for d in docs("kubernetes/delivery/canary.yaml")}
    steps = docs_["Rollout"]["spec"]["strategy"]["canary"]["steps"]
    weights = [s["setWeight"] for s in steps if "setWeight" in s]
    assert weights == [10, 25, 50, 100] and sum("analysis" in s for s in steps) == 4
    metrics = {m["name"]: m for m in docs_["AnalysisTemplate"]["spec"]["metrics"]}
    assert metrics["success-rate"]["successCondition"] == "len(result) > 0 && result[0] >= 0.99"
    assert metrics["p95-latency"]["successCondition"] == "len(result) > 0 && result[0] < 0.3"
    assert all(m["failureLimit"] == 0 for name, m in metrics.items() if name != "availability")
    assert docs_["PodMonitor"]["spec"]["podTargetLabels"] == ["rollouts-pod-template-hash"]
    deploy = (ROOT / "deploy/gcp/deploy_on_vm.sh").read_text()
    assert "argo/argo-rollouts" in deploy and "kubernetes/delivery/canary.yaml" in deploy


def test_lab_declares_and_probes_its_correct_business_answer():
    import json
    import re

    lab = {(d["kind"], d["metadata"]["name"]): d for d in docs("kubernetes/chaos/lab.yaml")}
    annotations = lab[("Deployment", "chaos-shop")]["metadata"]["annotations"]
    expect = annotations["nexora.ai/functional-expect"]
    assert annotations["nexora.ai/functional-path"] == "quote/2"
    assert [bool(re.search(expect, json.dumps({"quantity": 2, "total": t}))) for t in (20, 19, 200)] == [True, False, False]
    code = lab[("ConfigMap", "chaos-shop-code")]["data"]["shop.py"]
    assert '"wrong-output"' in code and '"http503"' in code
    probes = {d["metadata"]["name"]: d for d in docs("kubernetes/monitoring/probes.yaml") if d["kind"] == "Probe"}
    business = probes["nexora-lab-business"]["spec"]
    assert business["targets"]["staticConfig"]["static"] == ["http://chaos-shop.nexora-chaos.svc:8000/quote/2"]
    assert business["targets"]["staticConfig"]["labels"]["deployment"] == "chaos-shop"
    modules = yaml.safe_load((ROOT / "kubernetes/monitoring/blackbox-values.yaml").read_text())["config"]["modules"]
    assert modules[business["module"]]["http"]["fail_if_body_not_matches_regexp"] == ['"total"\\s*:\\s*20\\b']
    assert modules["http_selftest"]["http"]["fail_if_body_not_matches_regexp"] == ['"passed"\\s*:\\s*true']
    policy = next(d for d in docs("kubernetes/monitoring/probes.yaml") if d["kind"] == "NetworkPolicy")
    assert policy["spec"]["ingress"] == [{"from": [{"podSelector": {"matchLabels": {"app.kubernetes.io/name": "prometheus"}}}]}]


def test_operations_dashboard_is_rendered_from_live_queries_only():
    import json

    from scripts.render_operations_dashboard import JSON_OUT, YAML_OUT, build

    assert json.loads(JSON_OUT.read_text()) == build(), "run python -m scripts.render_operations_dashboard"
    configmap = yaml.safe_load(YAML_OUT.read_text())
    assert json.loads(configmap["data"]["operations.json"]) == build()
    targets = [t for p in build()["panels"] for t in p.get("targets", [])]
    assert len(targets) >= 35 and all(t["expr"] and t["datasource"]["type"] == "prometheus" for t in targets)
    for metric in ["nexora_mttd_seconds", "nexora_mttr_seconds", "probe_success", "nexora_watchdog_check_ok",
                   "nexora_ci_success_ratio", "node_cpu_seconds_total", "nexora_heartbeat_age_seconds"]:
        assert any(metric in t["expr"] for t in targets), metric
