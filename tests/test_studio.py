"""Read-only UI integrations report observed resources and retain operator authorization."""
from types import SimpleNamespace

import pytest

HEADERS = {"Authorization": "Bearer test-secret"}


@pytest.mark.parametrize('code,state', [(403, 'Unavailable'), (404, 'Not configured')])
def test_integration_reports_api_failure_without_manufacturing_health(client, monkeypatch, code, state):
    from kubernetes.client.exceptions import ApiException
    def listing(*args, **kwargs):
        raise ApiException(status=code)
    monkeypatch.setattr('backend.services.kubernetes_service.KubernetesService', lambda: SimpleNamespace(api_client=None))
    monkeypatch.setattr('kubernetes.client.CustomObjectsApi', lambda _: SimpleNamespace(list_namespaced_custom_object=listing))
    result = client.get('/api/studio/integrations/rollouts', headers=HEADERS)
    assert result.status_code == 200
    assert result.json()['status'] == state
    assert result.json()['http_status'] == code
    assert result.json()['items'] == []


def test_rollout_evidence_is_an_actual_read_and_has_no_mutation(client, monkeypatch):
    calls = []
    def listing(*args, **kwargs):
        calls.append(args)
        return {'items': [{'metadata': {'name': 'canary-shop', 'namespace': 'nexora-delivery', 'generation': 5},
                           'spec': {'replicas': 5}, 'status': {'phase': 'Degraded', 'message': 'Analysis failed'}}]}
    monkeypatch.setattr('backend.services.kubernetes_service.KubernetesService', lambda: SimpleNamespace(api_client=None))
    monkeypatch.setattr('kubernetes.client.CustomObjectsApi', lambda _: SimpleNamespace(list_namespaced_custom_object=listing))
    result = client.get('/api/studio/integrations/rollouts', headers=HEADERS).json()
    assert calls == [('argoproj.io', 'v1alpha1', 'nexora-delivery', 'rollouts')]
    assert result['items'][0]['status']['phase'] == 'Degraded'
    assert result['items'][0]['generation'] == 5


def test_studio_exposes_no_write_route():
    from backend.api.studio import router
    assert all(route.methods == {'GET'} for route in router.routes)


def test_developer_cannot_read_operator_configuration(client, monkeypatch):
    from backend.core.config import settings
    monkeypatch.setattr(settings(), 'access_users_json', '{"dev":{"role":"developer","token":"developer-test-value"}}')
    result = client.get('/api/studio/configuration', headers={'Authorization': 'Bearer developer-test-value'})
    assert result.status_code == 403


def test_studio_rbac_can_only_read_rollout_and_policy_evidence():
    from pathlib import Path
    import yaml
    root = Path(__file__).resolve().parents[1]
    docs = list(yaml.safe_load_all((root / 'kubernetes/platform/studio-reader.yaml').read_text()))
    roles = [doc for doc in docs if doc['kind'] in {'Role', 'ClusterRole'}]
    assert len(roles) == 2
    for role in roles:
        for rule in role['rules']:
            assert rule['verbs'] == ['get', 'list']
            assert set(rule['resources']) <= {'rollouts', 'validatingpolicies', 'policyreports'}


def test_policy_reports_summarise_results_and_list_violations():
    from backend.api.studio import policy_reports

    class Api:
        def list_cluster_custom_object(self, group, version, plural, **kwargs):
            assert (group, version, plural) == ("wgpolicyk8s.io", "v1alpha2", "policyreports")
            return {"items": [
                {"metadata": {"namespace": "nexora"}, "scope": {"kind": "Deployment", "name": "api"},
                 "results": [{"result": "pass", "policy": "nexora-workload-security", "rule": "limits"}]},
                {"metadata": {"namespace": "nexora-chaos"}, "scope": {"kind": "Pod", "name": "x"},
                 "results": [{"result": "fail", "policy": "nexora-workload-security", "rule": "non-root",
                              "message": "runAsNonRoot must be true", "severity": "high"}]},
            ]}

    value = policy_reports(Api())
    assert value["totals"]["pass"] == 1 and value["totals"]["fail"] == 1 and value["reports"] == 2
    assert value["violations"] == [{"result": "fail", "policy": "nexora-workload-security", "rule": "non-root",
                                    "severity": "high", "namespace": "nexora-chaos", "resource": "Pod/x",
                                    "message": "runAsNonRoot must be true"}]

    class Down:
        def list_cluster_custom_object(self, *args, **kwargs):
            raise TimeoutError("api server slow")

    assert policy_reports(Down())["totals"] is None


def test_generation_supervision_uses_recorded_time_and_the_actual_deadline(monkeypatch):
    from datetime import timedelta
    from backend.models.tables import now
    from backend.core.config import settings
    from backend.api.generator import job_supervision
    cfg = settings()
    moment = now()
    job = SimpleNamespace(status='running', created_at=moment - timedelta(seconds=50),
                          updated_at=moment - timedelta(seconds=cfg.watchdog_job_heartbeat_seconds + 10))
    value = job_supervision(job)
    assert value['watchdog']['state'] == 'Deadline exceeded'
    assert value['watchdog']['heartbeat_age_seconds'] >= cfg.watchdog_job_heartbeat_seconds
    assert value['elapsed_seconds'] >= 50
    monkeypatch.setattr(cfg, 'watchdog_enabled', False)
    assert job_supervision(job)['watchdog']['state'] == 'Disabled'


def test_policy_evidence_matches_the_actual_admission_manifest(client, monkeypatch):
    from pathlib import Path
    import yaml
    root = Path(__file__).resolve().parents[1]
    policy = yaml.safe_load((root / 'kubernetes/security/kyverno-policies.yaml').read_text())
    assert policy['kind'] == 'ValidatingPolicy'
    calls = []
    def listing(*args, **kwargs):
        calls.append(args)
        return {'items': [policy]}
    monkeypatch.setattr('backend.services.kubernetes_service.KubernetesService', lambda: SimpleNamespace(api_client=None))
    monkeypatch.setattr('kubernetes.client.CustomObjectsApi', lambda _: SimpleNamespace(list_cluster_custom_object=listing))
    value = client.get('/api/studio/integrations/policies', headers=HEADERS).json()
    # First the enforced policy itself, then its background-scan reports (results for existing resources).
    assert calls == [(*policy['apiVersion'].split('/'), 'validatingpolicies'), ('wgpolicyk8s.io', 'v1alpha2', 'policyreports')]
    assert value['items'][0]['name'] == policy['metadata']['name']
    assert value['items'][0]['kind'] == 'ValidatingPolicy'
    assert value['items'][0]['spec']['validationActions'] == ['Deny']
