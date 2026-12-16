"""KubernetesService.rollout_snapshot: what one bounded observation of a release contains."""

from types import SimpleNamespace

from backend.services.kubernetes_service import KubernetesService
from backend.services.rollout_classifier import candidate_pods
from tests.rollout_fixtures import NEW_POD, OLD_POD, OLD_HASH, deployment, event, pod, replica_set


class Api:
    def __init__(self, **responses):
        self.responses = responses
        self.calls = []

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            value = self.responses[name]
            if isinstance(value, Exception):
                raise value
            return value
        return call


def service(apps, core):
    kube = KubernetesService.__new__(KubernetesService)
    kube.apps, kube.core, kube.namespace = apps, core, "nexora"
    kube.api_client = SimpleNamespace(sanitize_for_serialization=lambda value: value)
    return kube


def full_pod(**kwargs):
    item = pod(**kwargs)
    item["spec"]["containers"] = [{"name": "app", "image": "ghcr.io/acme/app:new", "env": [{"name": "X", "value": "y"}]}]
    return item


def test_snapshot_is_bounded_and_keeps_only_status_fields():
    rs_new, rs_old = replica_set(), replica_set(revision="3", template_hash=OLD_HASH)
    rs_new["metadata"]["annotations"]["nexora.ai/healthy-template"] = "{...large...}"
    events = [event("Unhealthy", "Readiness probe failed: token=abc123 HTTP 503", count=2),
              event("Pulled", "Container image already present on machine", type_="Normal"),
              event("Scheduled", "unrelated pod", name="other-pod", type_="Normal")]
    apps = Api(read_namespaced_deployment=deployment(), list_namespaced_replica_set={"items": [rs_new, rs_old]})
    core = Api(list_namespaced_pod={"items": [full_pod(), full_pod(name=OLD_POD, template_hash=OLD_HASH)]},
               list_namespaced_event={"items": events})
    snap = service(apps, core).rollout_snapshot("nexora-app", event_limit=30)
    assert [rs["metadata"]["annotations"] for rs in snap["replica_sets"]] == [
        {"deployment.kubernetes.io/revision": "4"}, {"deployment.kubernetes.io/revision": "3"}]
    assert all("containers" not in p["spec"] for p in snap["pods"])  # no env values or commands are copied
    assert [e["involvedObject"]["name"] for e in snap["events"]] == [NEW_POD, NEW_POD]
    assert "abc123" not in snap["events"][0]["message"]
    assert snap["errors"] == []
    assert [p["metadata"]["name"] for p in candidate_pods(snap)] == [NEW_POD]
    # Every list call is bounded and scoped to the Deployment's selector.
    pod_call = core.calls[0]
    assert pod_call[2]["label_selector"] == "app=nexora-app" and pod_call[2]["limit"] == 50
    assert core.calls[1][2]["limit"] == 500


def test_snapshot_survives_missing_replicaset_and_event_access():
    apps = Api(read_namespaced_deployment=deployment(), list_namespaced_replica_set=PermissionError("forbidden"))
    core = Api(list_namespaced_pod={"items": [full_pod(), full_pod(name=OLD_POD, template_hash=OLD_HASH)]},
               list_namespaced_event=PermissionError("forbidden"))
    snap = service(apps, core).rollout_snapshot("nexora-app")
    assert snap["errors"] == ["replicasets unavailable (PermissionError)", "events unavailable (PermissionError)"]
    # Fallback: pods running the template's image are the candidates (both here, as the image is the same).
    assert all(p["nexora_candidate"] for p in snap["pods"])
