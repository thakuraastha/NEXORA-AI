"""Git-based rollback of a manual-sync Argo CD Application through the Kubernetes API (fake API, no cluster)."""
import copy
import json

import pytest

from scripts import gitops_rollback as rb

SHA = "0123456789abcdef0123456789abcdef01234567"


class FakeApi:
    def __init__(self, app):
        self.app, self.calls = app, []

    def get_namespaced_custom_object(self, group, version, namespace, plural, name):
        self.calls.append(("get", group, version, namespace, plural, name))
        if name != self.app["metadata"]["name"]:
            raise LookupError(name)
        return copy.deepcopy(self.app)

    def patch_namespaced_custom_object(self, group, version, namespace, plural, name, body):
        self.calls.append(("patch", group, version, namespace, plural, name, body))


def application(**spec):
    return {"metadata": {"name": "nexora-platform-chart", "namespace": "argocd"},
            "spec": {"source": {"repoURL": "https://example.invalid/r.git", "path": "charts/nexora", "targetRevision": "main"},
                     "syncPolicy": {}, **spec},
            "status": {"operationState": {"phase": "Succeeded"}}}


def run(argv, api, exists=lambda sha: True):
    return rb.main(argv, api_factory=lambda: api, exists=exists)


def test_dry_run_is_the_default_and_changes_nothing(capsys):
    api = FakeApi(application())
    assert run(["nexora-platform-chart", SHA], api) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["applied"] is False and report["current_revision"] == "main" and report["target_revision"] == SHA
    assert [c[0] for c in api.calls] == ["get"]
    assert report["patch"]["spec"] == {"source": {"targetRevision": SHA}}


def test_confirm_pins_the_revision_and_requests_one_sync_in_a_single_patch(capsys):
    api = FakeApi(application())
    assert run(["nexora-platform-chart", SHA, "--confirm"], api) == 0
    assert json.loads(capsys.readouterr().out)["applied"] is True
    (patch,) = [c for c in api.calls if c[0] == "patch"]
    assert patch[1:6] == ("argoproj.io", "v1alpha1", "argocd", "applications", "nexora-platform-chart")
    body = patch[6]
    assert body["spec"]["source"]["targetRevision"] == SHA and body["operation"]["sync"]["revision"] == SHA
    assert set(body) == {"spec", "operation"} and set(body["spec"]) == {"source"}


def test_dry_run_and_confirm_are_mutually_exclusive():
    with pytest.raises(SystemExit):
        run(["nexora-platform-chart", SHA, "--dry-run", "--confirm"], FakeApi(application()))


@pytest.mark.parametrize("name, revision", [
    ("nexora-platform-chart", "main"),                 # branch names move; only a commit is a rollback target
    ("nexora-platform-chart", SHA[:12]),               # abbreviated SHAs are ambiguous
    ("nexora-platform-chart", SHA.upper()),
    ("nexora-platform-chart", "0" * 40),
    ("nexora-platform-chart", SHA + "; rm -rf /"),
    ("Bad_Name", SHA),
    ("nexora-cluster-config", SHA),                    # detection-only: must never be synced
])
def test_invalid_input_is_refused_before_any_cluster_connection(name, revision, capsys):
    def factory():
        raise AssertionError("no API client may be created for invalid input")
    assert rb.main([name, revision, "--confirm"], api_factory=factory, exists=lambda sha: True) == 2
    assert "error" in json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("app, message", [
    (application(syncPolicy={"automated": {"prune": True}}), "automated sync"),
    ({**application(), "operation": {"sync": {"revision": "x"}}}, "already in progress"),
    ({**application(), "status": {"operationState": {"phase": "Running"}}}, "already in progress"),
    ({"metadata": {"name": "nexora-platform-chart"}, "spec": {"sources": []}}, "single spec.source"),
])
def test_unsafe_application_states_are_refused_without_patching(app, message, capsys):
    api = FakeApi(app)
    assert run(["nexora-platform-chart", SHA, "--confirm"], api) == 2
    assert message in json.loads(capsys.readouterr().out)["error"]
    assert all(c[0] != "patch" for c in api.calls)


def test_unknown_commit_is_refused_before_reading_the_application(capsys):
    api = FakeApi(application())
    assert run(["nexora-platform-chart", SHA, "--confirm"], api, exists=lambda sha: False) == 2
    assert "not found" in json.loads(capsys.readouterr().out)["error"] and api.calls == []


def test_commit_lookup_uses_the_local_clone():
    head = rb.subprocess.run(["git", "-C", str(rb.ROOT), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    if len(head) != 40:
        pytest.skip("not a git checkout")
    assert rb.commit_exists(head) and not rb.commit_exists("f" * 40)
