"""GitOps: drift status summary, read-only access, and detection-only Argo CD configuration."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_drift_summary_lists_only_resources_that_differ_from_git():
    from backend.api.gitops import summarize

    app = {"status": {"sync": {"status": "OutOfSync", "revision": "abc1234def"}, "health": {"status": "Healthy"},
                      "reconciledAt": "2026-12-01T00:00:00Z",
                      "resources": [{"kind": "ValidatingPolicy", "name": "nexora-workload-security", "status": "OutOfSync"},
                                    {"kind": "ConfigMap", "namespace": "monitoring", "name": "x", "status": "Synced"}]}}
    result = summarize(app)
    assert result["sync_status"] == "OutOfSync" and result["git_revision"] == "abc1234def"
    assert result["drifted_resources"] == [{"kind": "ValidatingPolicy", "namespace": "", "name": "nexora-workload-security",
                                            "status": "OutOfSync"}]


def test_gitops_status_requires_authentication(client):
    assert client.get("/api/gitops/status").status_code == 401


def test_argo_cd_detects_drift_without_competing_with_the_pipeline():
    docs = [d for d in yaml.safe_load_all((ROOT / "kubernetes/gitops/application.yaml").read_text()) if d]
    app = next(d for d in docs if d["kind"] == "Application")
    assert app["spec"]["source"]["targetRevision"] == "main" and app["spec"]["syncPolicy"] == {}
    include = app["spec"]["source"]["directory"]["include"]
    for path in ["security/kyverno-policies.yaml", "monitoring/alerts.yaml", "monitoring/logging.yaml"]:
        assert path in include and (ROOT / "kubernetes" / path).exists()
    assert "PLATFORM_IMAGE" not in "".join((ROOT / "kubernetes" / p).read_text() for p in include.strip("{}").split(","))
    role = next(d for d in docs if d["kind"] == "Role")
    assert role["rules"][0]["verbs"] == ["get", "list", "watch"]
    rule = next(d for d in docs if d["kind"] == "PrometheusRule")["spec"]["groups"][0]["rules"][0]
    assert rule["alert"] == "NexoraConfigDrift" and 'sync_status="OutOfSync"' in rule["expr"]
    deploy = (ROOT / "deploy/gcp/deploy_on_vm.sh").read_text()
    assert "nexora-github-token/versions/latest:access" in deploy and '"password": token' in deploy
    values = yaml.safe_load((ROOT / "kubernetes/gitops/argo-cd-values.yaml").read_text())
    assert values["dex"]["enabled"] is False and "ingress" not in values.get("server", {})
