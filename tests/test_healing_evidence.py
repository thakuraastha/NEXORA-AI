"""Evidence-grounded self-healing diagnosis: metrics, the business check's answer and the rollout change are
measured facts in the evidence, and specific signatures turn them into confirmed causes."""
import copy
import re

import pytest

from tests.test_self_healing import evidence, healing, pod, template  # noqa: F401 (healing is a fixture)


def lab_evidence(mode_before="none", mode_after="wrong-output", business=None, metrics=None):
    before, after = template(), template()
    before["spec"]["containers"][0]["env"] = [{"name": "CHAOS_MODE", "value": mode_before},
                                              {"name": "API_TOKEN", "value": "old-secret-value"}]
    after["spec"]["containers"][0]["env"] = [{"name": "CHAOS_MODE", "value": mode_after},
                                             {"name": "API_TOKEN", "value": "new-secret-value"}]
    ready = pod(waiting_reason="", restarts=0, ready=True, last_terminated_reason="")
    item = evidence([ready], [{"revision": 7, "template": before}, {"revision": 8, "template": after}], after)
    item["logs"] = [{"pod": "shop-1", "previous": False, "text": "INFO: Uvicorn running\nGET /quote/2 200"}]
    item["events"] = []
    item["alert"] = "NexoraLabAppIncorrect"
    item["business_check"] = business
    item["metrics"] = metrics or {}
    return item


WRONG = {"path": "quote/2", "expect": '"total":\\s*20\\b', "status": 200, "body": '{"quantity":2,"total":19}', "matches": False}
ERROR = {"path": "quote/2", "expect": '"total":\\s*20\\b', "status": 503, "body": '{"status":"unavailable"}', "matches": False}


def test_wrong_answer_with_http_200_is_diagnosed_as_incorrect_output_not_a_probe_failure():
    from backend.services.healing_service import evidence_log
    from backend.services.rag_service import deterministic_diagnosis

    log = evidence_log(lab_evidence(business=WRONG))
    assert 'business check GET /quote/2: HTTP 200; expected /"total":\\s*20\\b/; returned an unexpected answer' in log
    assert "Pod template changed in revision 8 (from revision 7): container app env API_TOKEN: [REDACTED] -> [REDACTED]" in log
    assert "CHAOS_MODE: none -> wrong-output" in log and "secret-value" not in log
    result = deterministic_diagnosis(log)
    assert result["confidence"] == "confirmed"
    assert "incorrect business result" in result["summary"]
    assert "probe" not in result["summary"].lower()
    assert any("latest rollout" in cause for cause in result["possible_causes"])


def test_server_error_on_the_business_check_is_a_specific_cause():
    from backend.services.healing_service import evidence_log
    from backend.services.rag_service import deterministic_diagnosis

    result = deterministic_diagnosis(evidence_log(lab_evidence(mode_after="http503", business=ERROR)))
    assert result["confidence"] == "confirmed" and "server error" in result["summary"]


def test_cpu_throttling_comes_from_metrics_not_guesswork():
    from backend.services.healing_service import evidence_log
    from backend.services.rag_service import deterministic_diagnosis

    calm = evidence_log(lab_evidence(business=None, metrics={"cpu_throttled_ratio": 0.1}))
    assert "CPU throttling" not in calm
    hot = evidence_log(lab_evidence(business=None, metrics={"cpu_throttled_ratio": 0.62, "restarts_15m": 0.0,
                                                            "probe_success": "unavailable"}))
    assert "metrics (Prometheus): cpu_throttled_ratio=0.62 restarts_15m=0.0 probe_success=unavailable" in hot
    assert "CPU throttling: 62% of CPU periods throttled by the container limit" in hot
    result = deterministic_diagnosis(hot)
    assert result["confidence"] == "confirmed" and "cpu limit" in result["summary"].lower()


@pytest.mark.parametrize("line,summary", [
    ("FATAL: cannot load the product catalogue: KeyError 'CATALOG_URL'", "environment variable"),
    ("ValueError: invalid literal for int() with base 10: 'abc' from os.getenv('WORKERS')", "environment variable"),
    ("sqlalchemy.exc.OperationalError: (psycopg2.OperationalError) could not connect to server", "database"),
])
def test_new_failure_classes_are_specific(line, summary):
    from backend.services.rag_service import deterministic_diagnosis

    result = deterministic_diagnosis(line)
    assert summary in result["summary"].lower() and result["confidence"] == "confirmed"


def test_template_change_ignores_identical_revisions_and_reports_resources():
    from backend.services.healing_service import template_change

    same = lab_evidence(business=None)
    same["revisions"] = [{"revision": 8, "template": same["template"]}]
    assert template_change(same) is None
    bigger = copy.deepcopy(same["template"])
    bigger["spec"]["containers"][0]["resources"]["limits"]["memory"] = "256Mi"
    change = template_change({**same, "template": bigger, "revisions": same["revisions"] + [{"revision": 9, "template": bigger}]})
    assert change["from_revision"] == 8 and change["to_revision"] == 9
    assert change["changes"] and "256Mi" in change["changes"][0]


class Response:
    def __init__(self, payload, fail=False):
        self.payload, self.fail = payload, fail

    def raise_for_status(self):
        if self.fail:
            raise RuntimeError("HTTP 500")

    def json(self):
        return self.payload


def test_prometheus_evidence_reports_values_absence_and_outage_honestly(monkeypatch):
    import httpx

    from backend.services import healing_service

    queries = []

    class Client:
        def __init__(self, timeout):
            assert timeout == 5

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url, params):
            queries.append(params["query"])
            if "throttled" in params["query"]:
                return Response({}, fail=True)
            if "probe_success" in params["query"]:
                return Response({"data": {"result": []}})
            return Response({"data": {"result": [{"value": [0, "0.97123"]}]}})

    monkeypatch.setattr(httpx, "Client", Client)
    values = healing_service.prometheus_evidence("nexora-chaos", "chaos-shop")
    assert values["memory_limit_ratio"] == 0.971 and values["probe_success"] is None
    assert values["cpu_throttled_ratio"] == "unavailable"
    # Every query is scoped to the workload, never cluster-wide.
    assert all('namespace="nexora-chaos"' in q for q in queries)
    assert all('pod=~"chaos-shop-' in q or 'deployment="chaos-shop"' in q for q in queries)
    # Each query must parse in PromQL: found live on 1 Dec, re.escape wrote "chaos\\-shop" and Prometheus
    # answered HTTP 400 "unknown escape sequence" for every query, so every metric read "unavailable".
    for q in queries:
        for literal in re.findall(r'"((?:[^"\\]|\\.)*)"', q):
            promql_string(literal)


PROMQL_ESCAPES = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v",
                  "\\": "\\", '"': '"', "'": "'"}


def promql_string(literal):
    """Decode a double-quoted PromQL string body as Prometheus does (Go escapes); unknown escapes are errors."""
    out, i = [], 0
    while i < len(literal):
        if literal[i] == "\\":
            assert literal[i + 1] in PROMQL_ESCAPES, f"PromQL rejects the escape \\{literal[i + 1]} in {literal!r}"
            out.append(PROMQL_ESCAPES[literal[i + 1]])
            i += 2
        else:
            out.append(literal[i])
            i += 1
    return "".join(out)


@pytest.mark.parametrize("name, own, other", [
    ("chaos-shop", "chaos-shop-575d78cd6b-kf8gt", "chaos-shopper-575d78cd6b-kf8gt"),
    ("web.v2", "web.v2-6d4b48c488-q9n5r", "webxv2-6d4b48c488-q9n5r"),
])
def test_pod_pattern_is_a_valid_promql_string_and_matches_only_the_workloads_pods(name, own, other):
    from backend.services import healing_service

    pattern = re.compile(promql_string(healing_service.pod_pattern(name)))
    assert pattern.fullmatch(own) and not pattern.fullmatch(other)


class Proxy:
    def __init__(self, status, body, raise_status=None):
        self.status, self.body, self.raise_status = status, body, raise_status

    def connect_get_namespaced_service_proxy_with_path(self, name, namespace, path, **kwargs):
        assert name == "chaos-shop:http" and path == "quote/2"
        if self.raise_status:
            from kubernetes.client.exceptions import ApiException

            error = ApiException(status=self.raise_status)
            error.body = b'{"status":"unavailable"}'
            raise error
        return type("R", (), {"status": self.status, "data": self.body.encode()})()


@pytest.mark.parametrize("status,body,raise_status,matches", [
    (200, '{"quantity":2,"total":20}', None, True),
    (200, '{"quantity":2,"total":19}', None, False),
    (None, "", 503, False),
])
def test_business_check_reads_the_declared_answer(status, body, raise_status, matches):
    from backend.services.healing_service import Cluster

    cluster = Cluster.__new__(Cluster)
    cluster.core = Proxy(status, body, raise_status)
    deployment = {"metadata": {"annotations": {"nexora.ai/functional-path": "quote/2",
                                               "nexora.ai/functional-expect": '"total":\\s*20\\b'}}}
    result = cluster.business_check("nexora-chaos", "chaos-shop", deployment)
    assert result["matches"] is matches
    assert result["status"] == (raise_status or status)
    assert cluster.business_check("nexora-chaos", "chaos-shop", {"metadata": {}}) is None


def test_model_summary_that_misses_a_measured_cause_is_flagged(monkeypatch):
    from backend.services import rag_service
    from backend.services.healing_service import evidence_log

    log = evidence_log(lab_evidence(business=WRONG))
    lines = log.splitlines()
    monkeypatch.setattr(rag_service, "retrieve", lambda q: [])
    monkeypatch.setattr(rag_service, "complete_json", lambda *a, **kw: {
        "summary": "The pod is failing its readiness probe", "possible_causes": ["probe misconfigured"],
        "evidence_line_numbers": [1], "recommended_checks": ["x"], "corrective_actions": ["x"], "uncertainty": "x"})
    result = rag_service.model_diagnosis(log)
    measured = "The application returns an incorrect business result while its containers are running"
    assert len(lines) > 1 and result["deterministic_findings"] == [measured]
    # The measured cause is the headline; the model's contradicting reading is kept, labelled, not dropped.
    assert result["summary"] == measured and result["headline_source"] == "measurement"
    assert result["possible_causes"][0] == "AI's reading: The pod is failing its readiness probe"
    assert "not named by the model" in result["uncertainty"] and result["confidence"] == "confirmed"


def test_cpu_throttling_plans_a_bounded_cpu_increase_and_is_never_auto_cleared():
    from backend.services import healing_service

    item = lab_evidence(business=None, metrics={"cpu_throttled_ratio": 0.7})
    item["alert"] = "NexoraHealingCPUThrottled"
    plan = healing_service.plan_remediation(item, {"summary": "throttled", "signals": {}})
    assert plan["kind"] == "increase_cpu" and plan["level"] == 2
    assert plan["template"]["spec"]["containers"][0]["resources"]["limits"]["cpu"] == "400m"  # 200m x2
    at_ceiling = copy.deepcopy(item)
    at_ceiling["template"]["spec"]["containers"][0]["resources"]["limits"]["cpu"] = "1"
    assert healing_service.plan_remediation(at_ceiling, {"summary": "x"}) is None, "1 CPU is the bounded ceiling"

    class Ready:
        def deployment(self, namespace, name):
            raise AssertionError("pod state must not be consulted for a resource alert")

    run = type("Run", (), {"namespace": "nexora-chaos", "deployment": "shop"})()
    assert healing_service.already_healthy(Ready(), run, item) is False


def test_a_business_check_timeout_is_named_as_a_timeout():
    from backend.services.healing_service import evidence_log
    from backend.services.rag_service import deterministic_diagnosis

    slow = {"path": "quote/2", "expect": "x", "status": None, "body": "", "matches": False, "error": "timed out"}
    log = evidence_log(lab_evidence(mode_after="slow", business=slow))
    assert "no answer within 10 s:  (error: timed out)" in log, "without a measured duration, the limit is stated"
    assert "time limit" in deterministic_diagnosis(log)["summary"]


def test_a_wrong_headline_is_not_confirmed_even_if_a_listed_cause_is_right(monkeypatch):
    """Live 1 Dec: summary 'repeated restarts' for a wrong-output failure was graded confirmed."""
    from backend.services import rag_service
    from backend.services.healing_service import evidence_log

    log = evidence_log(lab_evidence(business=WRONG))
    monkeypatch.setattr(rag_service, "retrieve", lambda q: [])
    draft = {"summary": "The chaos-shop pod is experiencing repeated restarts",
             "possible_causes": ["The application returns a wrong business output"],
             "evidence_line_numbers": [1], "recommended_checks": ["x"], "corrective_actions": ["x"], "uncertainty": "x"}
    monkeypatch.setattr(rag_service, "complete_json", lambda *a, **kw: draft)
    result = rag_service.model_diagnosis(log)
    assert result["deterministic_findings"] and result["headline_source"] == "measurement"
    assert "restarts" not in result["summary"] and "AI's reading: The chaos-shop pod is experiencing repeated restarts" in result["possible_causes"]
    right = {**draft, "summary": "The application returns an incorrect business result (total 19, expected 20)"}
    monkeypatch.setattr(rag_service, "complete_json", lambda *a, **kw: right)
    agreed = rag_service.model_diagnosis(log)
    assert agreed["confidence"] == "confirmed" and agreed["headline_source"] == "model"
    assert agreed["summary"] == right["summary"] and not agreed["deterministic_findings"]


class _Api:
    """Kubernetes API double for Cluster.verify: dicts in, dicts out."""

    def __init__(self, pods, replica_sets, deployment):
        self.pods, self.replica_sets, self.deployment_doc = pods, replica_sets, deployment

    def read_namespaced_deployment(self, name, namespace, **kwargs):
        return self.deployment_doc

    def list_namespaced_replica_set(self, namespace, **kwargs):
        return {"items": self.replica_sets}

    def list_namespaced_pod(self, namespace, **kwargs):
        return {"items": self.pods}

    def connect_get_namespaced_service_proxy_with_path(self, name, namespace, path, **kwargs):
        body = b'{"status": "ok"}' if path == "health" else b'{"quantity":2,"total":20}'
        return type("R", (), {"status": 200, "data": body})()


def _pod(hash_, ready, waiting=""):
    return {"metadata": {"name": f"shop-{hash_}-x", "labels": {"app": "shop", "pod-template-hash": hash_}},
            "spec": {"containers": [{"image": "img@sha256:" + "a" * 64}]},
            "status": {"phase": "Running", "containerStatuses": [{"ready": ready, "restartCount": 3 if waiting else 0,
                                                                  "state": {"waiting": {"reason": waiting}} if waiting else {}}]}}


def test_verification_judges_the_new_release_not_a_leftover_crashing_pod():
    """Live 1 Dec: a correct OOM fix was reverted because the old ReplicaSet's crash-looping pod still ran."""
    from backend.services.healing_service import Cluster

    deployment = {"metadata": {"annotations": {"deployment.kubernetes.io/revision": "3",
                                               "nexora.ai/functional-path": "quote/2",
                                               "nexora.ai/functional-expect": '"total":\\s*20\\b'}},
                  "spec": {"selector": {"matchLabels": {"app": "shop"}}}}
    owner = [{"name": "shop"}]
    replica_sets = [{"metadata": {"labels": {"pod-template-hash": "new"}, "ownerReferences": owner,
                                  "annotations": {"deployment.kubernetes.io/revision": "3"}}},
                    {"metadata": {"labels": {"pod-template-hash": "old"}, "ownerReferences": owner,
                                  "annotations": {"deployment.kubernetes.io/revision": "2"}}}]
    api = _Api([_pod("new", True), _pod("old", False, "CrashLoopBackOff")], replica_sets, deployment)
    cluster = Cluster.__new__(Cluster)
    cluster.apps, cluster.core, cluster.serialize = api, api, lambda value: value
    template = {"spec": {"containers": [{"image": "img@sha256:" + "a" * 64}]}}
    result = cluster.verify("nexora-chaos", "shop", template, seconds=0)
    assert result["passed"] and result["checks"]["all_ready"] and result["checks"]["failure_cleared"]
    api.pods = [_pod("new", False, "CrashLoopBackOff")]
    assert not cluster.verify("nexora-chaos", "shop", template, seconds=0)["passed"], "the new release itself failing still fails"


def test_a_failed_verification_never_overwrites_someone_elses_later_change(client, healing):  # noqa: F811
    """Live 1 Dec: the revert restored the faulty pre-approval template over the operator's baseline."""
    from tests.test_self_healing import AUTH, FakeCluster, evidence, pod, run_to_validation

    class Contended(FakeCluster):
        def replace_template(self, namespace, name, template, expected_generation=None):
            super().replace_template(namespace, name, template, expected_generation)
            return 5

        def generation(self, namespace, name):
            return 6  # changed by another actor after NEXORA applied its fix

    cluster = Contended(evidence([pod(last_terminated_reason="OOMKilled")]), verification_passes=False)
    db, run = run_to_validation(client, healing, cluster)
    healing.Cluster = lambda: cluster
    result = client.post(f"/api/healing/runs/{run.id}/approve", json={"content_hash": run.content_hash}, headers=AUTH).json()
    assert result["status"] == "redeploy_failed" and "not reverted" in result["message"]
    assert len(cluster.patches) == 1, "only NEXORA's own fix was applied; no revert over the other change"
    from backend.models.tables import Incident
    from backend.services.incident_service import summary

    record = summary(db.get(Incident, run.incident_id))
    assert record["outcome"].startswith("fix deployed but not verified") and record["trusted"] is False


class SlowProxy:
    """What the Kubernetes client raises live when the proxied request outlives _request_timeout: urllib3 wraps
    the ReadTimeoutError in a MaxRetryError, so the class name says nothing about time (1 Dec, 3 of 3 runs)."""

    def connect_get_namespaced_service_proxy_with_path(self, name, namespace, path, **kwargs):
        from urllib3.exceptions import MaxRetryError, ReadTimeoutError

        raise MaxRetryError(None, "/api/v1/namespaces/nexora-chaos/services/chaos-shop:http/proxy/quote/2",
                            ReadTimeoutError(None, path, "Read timed out. (read timeout=10)"))


def test_a_wrapped_read_timeout_is_recorded_as_a_timeout_with_its_duration():
    from backend.services.healing_service import Cluster

    cluster = Cluster.__new__(Cluster)
    cluster.core = SlowProxy()
    deployment = {"metadata": {"annotations": {"nexora.ai/functional-path": "quote/2"}}}
    result = cluster.business_check("nexora-chaos", "chaos-shop", deployment)
    assert result["error"] == "timed out" and result["matches"] is False
    assert isinstance(result["seconds"], float)


def test_a_slow_business_check_is_a_specific_slow_response_cause(monkeypatch):
    """Live 1 Dec: all 3 slow-response diagnoses said 'repeated restarts'."""
    from backend.services import rag_service
    from backend.services.healing_service import evidence_log

    slow = {"path": "quote/2", "expect": "x", "status": None, "body": "", "matches": False, "error": "timed out",
            "seconds": 10.0}
    log = evidence_log(lab_evidence(mode_after="slow", business=slow))
    assert "no answer within 10.0 s" in log
    result = rag_service.deterministic_diagnosis(log)
    assert result["confidence"] == "confirmed" and "too slowly" in result["summary"]
    assert "slow_response" in result["signals"]
    monkeypatch.setattr(rag_service, "retrieve", lambda q: [])
    monkeypatch.setattr(rag_service, "complete_json", lambda *a, **kw: {
        "summary": "The chaos-shop pod is experiencing repeated restarts", "possible_causes": ["restarts"],
        "evidence_line_numbers": [1], "recommended_checks": ["x"], "corrective_actions": ["x"], "uncertainty": "x"})
    result = rag_service.model_diagnosis(log)
    assert "too slowly" in result["summary"] and result["headline_source"] == "measurement", "live: 2 of 2 said restarts"


def test_without_a_specific_measurement_the_model_headline_stands(monkeypatch):
    from backend.services import rag_service

    log = "event Warning BackOff pod/shop-1: Back-off restarting failed container\nINFO: starting"
    monkeypatch.setattr(rag_service, "retrieve", lambda q: [])
    monkeypatch.setattr(rag_service, "complete_json", lambda *a, **kw: {
        "summary": "The container exits during start-up", "possible_causes": ["bad start command"],
        "evidence_line_numbers": [1], "recommended_checks": ["x"], "corrective_actions": ["x"], "uncertainty": "x"})
    result = rag_service.model_diagnosis(log)
    assert result["summary"] == "The container exits during start-up" and result["headline_source"] == "model"
    assert result["possible_causes"] == ["bad start command"] and result["confidence"] == "probable"


def probe_evidence(liveness_restarts=2):
    """A rollout moved the probes to /healthz: the new pod is unready (and restarted by liveness), the old one
    keeps serving the correct answer. Probe fields as the API server returns them (with timeoutSeconds)."""
    def probed(path):
        item = template()
        probe = {"httpGet": {"path": path, "port": "http", "scheme": "HTTP"}, "timeoutSeconds": 1, "periodSeconds": 3}
        item["spec"]["containers"][0].update(readinessProbe=probe, livenessProbe=dict(probe, periodSeconds=10))
        return item

    before, after = probed("/health"), probed("/healthz")
    old = pod(pod="shop-1", waiting_reason="", restarts=0, ready=True, last_terminated_reason="")
    new = pod(pod="shop-2", waiting_reason="", restarts=liveness_restarts, ready=False, last_terminated_reason="")
    item = evidence([old, new], [{"revision": 7, "template": before}, {"revision": 8, "template": after}], after)
    item["verified_revision"] = 7
    item["alert"] = "NexoraHealingUnavailable"
    item["events"] = [{"type": "Warning", "reason": "Unhealthy", "object": "shop-2",
                       "message": "Readiness probe failed: HTTP probe failed with statuscode: 404"}]
    if liveness_restarts:
        item["events"].append({"type": "Normal", "reason": "Killing", "object": "shop-2",
                               "message": "Container app failed liveness probe, will be restarted"})
    item["logs"] = [{"pod": "shop-2", "previous": False, "text": 'INFO: "GET /healthz HTTP/1.1" 404 Not Found'}]
    item["business_check"] = {"path": "quote/2", "expect": '"total":\\s*20\\b', "status": 200,
                              "body": '{"quantity":2,"total":20}', "matches": True}
    return item


@pytest.mark.parametrize("liveness_restarts", [2, 0])
def test_a_probe_on_a_path_the_app_does_not_serve_is_a_specific_cause_and_rolled_back(liveness_restarts):
    """Chaos fault probe-failure: the business answer stays correct, so only the kubelet's 404 names the cause.
    With readiness alone wrong there are no restarts and no waiting reason, yet the release is still broken."""
    from backend.services import healing_service
    from backend.services.healing_service import evidence_log
    from backend.services.rag_service import deterministic_diagnosis

    item = probe_evidence(liveness_restarts)
    log = evidence_log(item)
    assert "readinessProbe" in log and "/healthz" in log and "answer matches" in log
    result = deterministic_diagnosis(log)
    assert result["confidence"] == "confirmed" and "probe_path_missing" in result["signals"]
    assert "probe" in result["summary"].lower() and "404" in result["summary"]
    plan = healing_service.plan_remediation(item, result)
    assert plan["kind"] == "rollback" and plan["verified_target"] is True
    restored = plan["template"]["spec"]["containers"][0]
    assert restored["readinessProbe"]["httpGet"]["path"] == restored["livenessProbe"]["httpGet"]["path"] == "/health"


def test_a_probe_failure_without_a_404_is_not_a_missing_path_and_unready_pods_alone_plan_nothing():
    from backend.services import healing_service
    from backend.services.rag_service import deterministic_diagnosis, grade

    refused = deterministic_diagnosis('Readiness probe failed: Get "http://10.0.0.7:8000/health": connect: connection refused')
    assert "probe_path_missing" not in refused["signals"] and "probe_failing" in refused["signals"]
    assert "connection refused" in refused["summary"] and "404" not in refused["summary"]
    bare = deterministic_diagnosis("Readiness probe failed:")
    assert list(bare["signals"]) == ["probe_failed"] and bare["confidence"] == "probable", "no status, no error: generic"
    item = probe_evidence(liveness_restarts=0)
    assert healing_service.plan_remediation(item, {"summary": "x", "signals": {}}) is None, "no signal, no restarts: a human decides"
    assert grade({"summary": "The readiness probe asks for a path the app does not serve"},
                 {"probe_path_missing": "x"}, "model") == "confirmed"
    assert grade({"summary": "The pod keeps restarting"}, {"probe_path_missing": "x"}, "model") == "probable"


def test_an_older_event_with_a_specific_cause_still_reaches_the_diagnosis():
    """Live 1 Dec (probe-failure): the 404 probe events were older than the newest 12 of 30 events."""
    from backend.services.healing_service import diagnostic_events, evidence_log
    from backend.services.rag_service import deterministic_diagnosis

    probe = {"type": "Warning", "reason": "Unhealthy", "object": "pod/shop-2",
             "message": "Readiness probe failed: HTTP probe failed with statuscode: 404"}
    noise = [{"type": "Normal", "reason": "Pulled", "object": f"pod/shop-{i}", "message": "Container image already present"}
             for i in range(20)]
    events = [probe] + noise
    kept = diagnostic_events(events)
    assert kept[0] is probe and kept[1:] == noise[-12:], "older signature events first, then the newest 12"
    assert diagnostic_events(noise) == noise[-12:], "without a signature nothing older is added"
    item = lab_evidence(business=None)
    item["events"] = events
    assert "probe_path_missing" in deterministic_diagnosis(evidence_log(item))["signals"]
