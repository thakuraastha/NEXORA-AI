"""Helm chart for the NEXORA platform (charts/nexora), staging values, and manual-sync Argo CD reconciliation.

The structural tests always run. The render tests need the helm binary and are skipped without it;
CI renders the chart separately with a digest-pinned Helm image.
"""
from pathlib import Path
import re
import shutil
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "charts/nexora"
IMAGE_REPOSITORY = "ghcr.io/example/nexora"
IMAGE_DIGEST = "sha256:" + "ab" * 32
HELM = shutil.which("helm")
needs_helm = pytest.mark.skipif(HELM is None, reason="helm binary not installed")


def load(path):
    return yaml.safe_load((CHART / path).read_text())


def merged(base, override):
    result = dict(base)
    for key, value in override.items():
        result[key] = merged(result[key], value) if isinstance(value, dict) and isinstance(result.get(key), dict) else value
    return result


def lookup(values, dotted):
    node = values
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return False
        node = node[part]
    return True


def quantity(text):
    match = re.fullmatch(r"([0-9.]+)(m|Mi|Gi)?", str(text))
    number, unit = float(match.group(1)), match.group(2)
    return number * {"m": 0.001, "Mi": 2**20, "Gi": 2**30, None: 1}[unit]


def render(*args):
    result = subprocess.run([HELM, "template", "nexora", str(CHART), *args], capture_output=True, text=True, timeout=60)
    return result, [d for d in yaml.safe_load_all(result.stdout) if d] if result.returncode == 0 else []


def keyed(documents):
    return {(d["kind"], d["metadata"]["name"]): d for d in documents}


def test_chart_structure_and_every_values_reference_resolves():
    chart = load("Chart.yaml")
    assert chart["apiVersion"] == "v2" and chart["name"] == "nexora" and chart["type"] == "application"
    templates = sorted((CHART / "templates").glob("*.yaml"))
    assert {p.name for p in templates} >= {"backend.yaml", "frontend.yaml", "namespace.yaml"}
    production = load("values.yaml")
    staging = merged(production, load("values-staging.yaml"))
    used = set()
    for path in [*templates, CHART / "templates/_helpers.tpl"]:
        used |= set(re.findall(r"\.Values\.([A-Za-z0-9_.]+)", path.read_text()))
    assert {"image.digest", "backend.resources", "frontend.resources", "namespace.name"} <= used
    for name, values in [("values.yaml", production), ("values-staging.yaml", staging)]:
        missing = sorted(key for key in used if not lookup(values, key))
        assert not missing, f"{name} lacks {missing}"
    # Staging overrides only keys the chart already defines (a typo would silently do nothing).
    def keys(tree, prefix=""):
        for key, value in tree.items():
            yield from keys(value, f"{prefix}{key}.") if isinstance(value, dict) and key != "resources" else [prefix + key]
    assert all(lookup(production, key) for key in keys(load("values-staging.yaml")))


def test_image_is_a_digest_value_and_production_values_match_platform_manifest():
    values = load("values.yaml")
    assert re.fullmatch(r"sha256:[a-f0-9]{64}", values["image"]["digest"])
    assert "@" not in values["image"]["repository"] and ":" not in values["image"]["repository"]
    helper = (CHART / "templates/_helpers.tpl").read_text()
    assert 'printf "%s@%s"' in helper and "^sha256:[a-f0-9]{64}$" in helper
    platform = keyed(d for d in yaml.safe_load_all((ROOT / "kubernetes/platform/platform.yaml").read_text()) if d)
    backend = platform[("Deployment", "nexora-backend")]["spec"]
    frontend = platform[("Deployment", "nexora-frontend")]["spec"]
    assert values["backend"]["resources"] == backend["template"]["spec"]["containers"][0]["resources"]
    assert values["frontend"]["resources"] == frontend["template"]["spec"]["containers"][0]["resources"]
    assert values["backend"]["serviceAccount"]["name"] == backend["template"]["spec"]["serviceAccountName"]
    assert values["backend"]["storage"] == platform[("PersistentVolumeClaim", "nexora-data")]["spec"]["resources"]["requests"]["storage"]
    assert values["namespace"] == {"name": "nexora", "create": False}
    assert "type: Recreate" in (CHART / "templates/backend.yaml").read_text()


def test_staging_is_smaller_and_isolated_from_production():
    production, staging = load("values.yaml"), merged(load("values.yaml"), load("values-staging.yaml"))
    assert staging["namespace"]["name"] == "nexora-platform-staging" and staging["namespace"]["create"] is True
    assert staging["backend"]["serviceAccount"]["name"] != "nexora-deployer"
    assert staging["serviceMonitor"]["enabled"] is False
    assert quantity(staging["backend"]["storage"]) < quantity(production["backend"]["storage"])
    for service in ["backend", "frontend"]:
        assert staging[service]["replicas"] <= production[service]["replicas"]
        for kind in ["requests", "limits"]:
            for resource in ["cpu", "memory"]:
                assert quantity(staging[service]["resources"][kind][resource]) < quantity(production[service]["resources"][kind][resource])


def test_chart_application_is_manual_sync_and_confined_to_staging():
    docs = {d["kind"]: d for d in yaml.safe_load_all((ROOT / "kubernetes/gitops/platform-chart-application.yaml").read_text()) if d}
    app, project = docs["Application"], docs["AppProject"]
    assert app["spec"]["syncPolicy"] == {} and "automated" not in yaml.safe_dump(app)
    assert app["spec"]["source"]["path"] == "charts/nexora"
    assert app["spec"]["source"]["repoURL"] == project["spec"]["sourceRepos"][0]
    for value_file in app["spec"]["source"]["helm"]["valueFiles"]:
        assert (CHART / value_file).exists()
    assert app["spec"]["source"]["helm"]["valueFiles"] == ["values-staging.yaml"]
    assert app["spec"]["destination"]["namespace"] == "nexora-platform-staging" == load("values-staging.yaml")["namespace"]["name"]
    assert app["spec"]["project"] == project["metadata"]["name"]
    assert [d["namespace"] for d in project["spec"]["destinations"]] == ["nexora-platform-staging"]
    assert project["spec"]["clusterResourceWhitelist"] == [{"group": "", "kind": "Namespace"}]
    # The detection-only Application does not pick the chart up, and the production path is unchanged.
    detection = next(d for d in yaml.safe_load_all((ROOT / "kubernetes/gitops/application.yaml").read_text()) if d)
    assert "platform-chart-application" not in detection["spec"]["source"]["directory"]["include"]
    deploy = (ROOT / "deploy/gcp/deploy_on_vm.sh").read_text()
    assert "charts/nexora" not in deploy and "platform-chart-application" not in deploy
    assert 'sed "s|PLATFORM_IMAGE|$PLATFORM_IMAGE|g" "$SRC/kubernetes/platform/platform.yaml"' in deploy


def test_ci_lints_and_renders_the_chart_with_a_digest_pinned_helm():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    step = next(s for s in workflow["jobs"]["verify"]["steps"] if s.get("name", "").startswith("Helm chart"))
    assert re.search(r"alpine/helm:[0-9.]+@sha256:[a-f0-9]{64}", step["run"])
    # The image's entrypoint is helm, so the step passes "lint" and "template" as arguments.
    assert " lint " in step["run"] and " template " in step["run"] and "values-staging.yaml" in step["run"]


@needs_helm
def test_rendered_production_chart_is_identical_to_platform_manifest():
    result, rendered = render("--set", f"image.repository={IMAGE_REPOSITORY}", "--set", f"image.digest={IMAGE_DIGEST}")
    assert result.returncode == 0, result.stderr
    text = (ROOT / "kubernetes/platform/platform.yaml").read_text().replace("PLATFORM_IMAGE", f"{IMAGE_REPOSITORY}@{IMAGE_DIGEST}")
    expected = keyed(d for d in yaml.safe_load_all(text) if d)
    assert keyed(rendered) == expected and len(rendered) == len(expected)


@needs_helm
def test_rendered_staging_chart_stays_in_staging():
    result, rendered = render("-f", str(CHART / "values-staging.yaml"))
    assert result.returncode == 0, result.stderr
    objects = keyed(rendered)
    assert objects[("Namespace", "nexora-platform-staging")]["metadata"]["labels"] == {"pod-security.kubernetes.io/enforce": "restricted"}
    assert all(d["metadata"].get("namespace") == "nexora-platform-staging" for d in rendered if d["kind"] != "Namespace")
    assert ("ServiceMonitor", "nexora-backend") not in objects
    backend = objects[("Deployment", "nexora-backend")]["spec"]
    assert backend["strategy"] == {"type": "Recreate"}
    assert backend["template"]["spec"]["serviceAccountName"] == "nexora-platform-staging-backend"


@needs_helm
@pytest.mark.parametrize("args, message", [
    (["--set", "image.digest=latest"], "image.digest must be sha256"),
    (["--set", "backend.replicas=2"], "backend.replicas must be 0 or 1"),
    (["--set", "namespace.create=true"], "production namespace is owned"),
])
def test_chart_refuses_unsafe_values(args, message):
    result, _ = render(*args)
    assert result.returncode != 0 and message in result.stderr
