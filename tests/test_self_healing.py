"""Self-healing: detect -> diagnose -> bounded remediation -> isolated validation -> approval -> redeploy."""
import copy

import pytest

AUTH = {"Authorization": "Bearer test-secret"}
DIGEST = "example.com/chaos/app@sha256:" + "a" * 64
OLD_DIGEST = "example.com/chaos/app@sha256:" + "b" * 64


def template(image=DIGEST, memory="128Mi"):
    return {"metadata": {"labels": {"app": "shop"}}, "spec": {"containers": [{
        "name": "app", "image": image, "resources": {"requests": {"cpu": "50m", "memory": "64Mi"},
                                                     "limits": {"cpu": "200m", "memory": memory}}}]}}


def evidence(pods, revisions=None, current=None):
    current = current or template()
    return {"namespace": "nexora-chaos", "deployment": "shop", "template": current, "replicas": 1, "pods": pods,
            "events": [{"type": "Warning", "reason": "BackOff", "object": "shop-1", "message": "Back-off restarting"}],
            "logs": [{"pod": "shop-1", "previous": True, "text": "MemoryError\nKilled"}],
            "revisions": revisions or [{"revision": 1, "template": current}]}


def pod(**overrides):
    return {"pod": "shop-1", "container": "app", "phase": "Running", "ready": False, "restarts": 3,
            "waiting_reason": "CrashLoopBackOff", "waiting_message": "", "last_terminated_reason": "Error",
            "last_exit_code": 1, **overrides}


class FakeCluster:
    def __init__(self, evidence, clone_passes=True, healthy_after_patch=True, verification_passes=True):
        self.state = evidence
        self.clone_passes, self.healthy_after_patch = clone_passes, healthy_after_patch
        self.verification_passes = verification_passes
        self.clones, self.patches = [], []
        self.spec_generation = 1  # metadata.generation: bumped by every spec change, like the API server

    def owner_deployment(self, namespace, pod):
        return "shop" if pod.startswith("shop-") else None

    def evidence(self, namespace, name):
        return {**copy.deepcopy(self.state), "generation": self.spec_generation, "resource_version": str(100 + self.spec_generation)}

    def deployment(self, namespace, name):
        # The controller has observed the current spec and every replica is updated and ready (a revert reads this).
        return {"metadata": {"generation": self.spec_generation, "resourceVersion": str(100 + self.spec_generation)},
                "spec": {"template": copy.deepcopy(self.state["template"]), "replicas": 1},
                "status": {"observedGeneration": self.spec_generation, "updatedReplicas": 1, "readyReplicas": 1}}

    def generation(self, namespace, name):
        return self.spec_generation

    def run_clone(self, run_id, namespace, template, seconds):
        self.clones.append(template)
        return {"passed": self.clone_passes, "reason": "observed", "observed": []}

    def replace_template(self, namespace, name, template, expected_generation=None):
        if expected_generation is not None and expected_generation != self.spec_generation:
            raise RuntimeError("JSON-patch test failed: /metadata/generation changed")
        self.patches.append(template)
        self.state["template"] = template
        self.spec_generation += 1
        return self.spec_generation

    def wait_healthy(self, namespace, name, seconds):
        return self.healthy_after_patch

    def verify(self, namespace, name, template, seconds=60):
        checks = {"functional_health": self.verification_passes, "approved_images_running": True,
                  "failure_cleared": True, "no_restarts_during_observation": True, "all_ready": True}
        return {"passed": all(checks.values()), "checks": checks, "observed_seconds": seconds}


def fake_diagnose(log, past_incidents=()):
    return {"summary": "Container killed for exceeding its memory limit" if "OOMKilled" in log else "Crash after rollout",
            "possible_causes": ["root cause"], "evidence": [], "recommended_checks": ["x"], "corrective_actions": ["x"],
            "uncertainty": "x", "references": [], "similar_incidents": list(past_incidents), "redacted_log": log}


@pytest.fixture
def healing(monkeypatch):
    from backend.core.config import settings
    from backend.services import healing_service

    monkeypatch.setattr(healing_service, "diagnose", fake_diagnose)
    monkeypatch.setattr(healing_service, "schedule", lambda run_id: None)
    monkeypatch.setattr(settings(), "healing_webhook_token", "webhook-secret")

    def no_cluster():
        raise AssertionError("Unit tests must not reach a Kubernetes cluster; inject FakeCluster")

    monkeypatch.setattr(healing_service, "Cluster", no_cluster)
    monkeypatch.setattr(healing_service, "REVERT_VERIFY_SECONDS", 0)  # FakeCluster reports a revert rolled out at once
    return healing_service


def test_oom_kill_plans_a_bounded_memory_increase(healing):
    plan = healing.plan_remediation(evidence([pod(last_terminated_reason="OOMKilled", waiting_reason="CrashLoopBackOff")]),
                                    {"summary": "oom"})
    assert plan["kind"] == "increase_memory"
    assert plan["template"]["spec"]["containers"][0]["resources"]["limits"]["memory"] == "256Mi"
    assert plan["changes"] == [{"container": "app", "memory_limit": ["128Mi", "256Mi"]}]
    capped = healing.plan_remediation(evidence([pod(last_terminated_reason="OOMKilled")], current=template(memory="1Gi")),
                                      {"summary": "oom"})
    assert capped is None, "already at the ceiling: no unbounded memory growth"


def test_broken_rollout_plans_rollback_to_previous_revision(healing):
    broken = template(image=DIGEST)
    revisions = [{"revision": 1, "template": template(image=OLD_DIGEST)}, {"revision": 2, "template": broken}]
    plan = healing.plan_remediation(evidence([pod(waiting_reason="ImagePullBackOff")], revisions, broken), {"summary": "x"})
    assert plan["kind"] == "rollback"
    assert plan["template"]["spec"]["containers"][0]["image"] == OLD_DIGEST
    assert healing.plan_remediation(evidence([pod()], [{"revision": 1, "template": broken}], broken), {"summary": "x"}) is None


def test_alerts_create_one_run_per_deployment_and_never_touch_the_platform(client, healing):
    from backend.models.tables import HealingRun

    alerts = [
        {"status": "firing", "labels": {"alertname": "NexoraHealingCrashLoop", "namespace": "nexora-chaos", "pod": "shop-1"}},
        {"status": "firing", "labels": {"alertname": "NexoraHealingNotReady", "namespace": "nexora-chaos", "deployment": "shop"}},
        {"status": "firing", "labels": {"alertname": "KubePodCrashLooping", "namespace": "nexora", "deployment": "nexora-backend"}},
        {"status": "resolved", "labels": {"alertname": "X", "namespace": "nexora-chaos", "deployment": "other"}},
    ]
    import backend.services.healing_service as module

    module_cluster = FakeCluster(evidence([pod()]))
    original = module.Cluster
    module.Cluster = lambda: module_cluster
    try:
        assert client.post("/api/healing/alerts", json={"alerts": alerts}).status_code == 401
        wrong = client.post("/api/healing/alerts", json={"alerts": alerts}, headers=AUTH)
        assert wrong.status_code == 401, "the workspace token is not the webhook credential"
        response = client.post("/api/healing/alerts", json={"alerts": alerts}, headers={"Authorization": "Bearer webhook-secret"})
    finally:
        module.Cluster = original
    assert response.status_code == 200 and len(response.json()["created_runs"]) == 1
    # The webhook credential can never approve anything.
    run_id = response.json()["created_runs"][0]
    assert client.post(f"/api/healing/runs/{run_id}/approve", json={"content_hash": "x"},
                       headers={"Authorization": "Bearer webhook-secret"}).status_code == 401
    assert client.post("/api/healing/runs", json={"namespace": "nexora", "deployment": "nexora-backend"},
                       headers=AUTH).status_code == 403
    del HealingRun


def run_to_validation(client, healing, cluster):
    from backend.core.database import get_db
    from backend.main import app

    db = next(app.dependency_overrides[get_db]())
    (run,) = healing.detect(db, [{"labels": {"namespace": "nexora-chaos", "deployment": "shop", "alertname": "manual"}}],
                            trigger="manual")
    healing.process(run.id, factory=lambda: _Same(db), cluster=cluster)
    db.refresh(run)
    return db, run


class _Same:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self.db

    def __exit__(self, *args):
        return False


def test_validated_remediation_waits_for_approval_then_redeploys_and_remembers(client, healing):
    from backend.models.tables import Incident

    cluster = FakeCluster(evidence([pod(last_terminated_reason="OOMKilled")]))
    db, run = run_to_validation(client, healing, cluster)
    healing.Cluster = lambda: cluster
    assert run.status == "awaiting_approval" and run.content_hash and cluster.clones
    assert cluster.patches == [], "nothing is redeployed before approval"
    incident = db.get(Incident, run.incident_id)
    assert incident.validation_status == "passed" and incident.deployment_status == "awaiting_approval"
    stale = client.post(f"/api/healing/runs/{run.id}/approve", json={"content_hash": "0" * 64}, headers=AUTH)
    assert stale.status_code == 409 and cluster.patches == []
    approved = client.post(f"/api/healing/runs/{run.id}/approve", json={"content_hash": run.content_hash}, headers=AUTH)
    assert approved.status_code == 200 and approved.json()["status"] == "healed"
    assert cluster.patches[0]["spec"]["containers"][0]["resources"]["limits"]["memory"] == "256Mi"
    db.refresh(incident)
    assert incident.deployment_status == "deployed" and incident_outcome(incident) == "resolved: validated fix deployed"


def incident_outcome(incident):
    from backend.services.incident_service import outcome

    return outcome(incident)


def test_failed_isolated_validation_blocks_redeploy(client, healing):
    cluster = FakeCluster(evidence([pod(last_terminated_reason="OOMKilled")]), clone_passes=False)
    _, run = run_to_validation(client, healing, cluster)
    healing.Cluster = lambda: cluster
    assert run.status == "validation_failed"
    assert client.post(f"/api/healing/runs/{run.id}/approve", json={"content_hash": run.content_hash},
                       headers=AUTH).status_code == 409
    assert cluster.patches == []


def test_unhealthy_redeploy_is_reverted_and_recorded(client, healing):
    from backend.models.tables import Incident

    cluster = FakeCluster(evidence([pod(last_terminated_reason="OOMKilled")]), healthy_after_patch=False)
    original = copy.deepcopy(cluster.state["template"])
    db, run = run_to_validation(client, healing, cluster)
    healing.Cluster = lambda: cluster
    result = client.post(f"/api/healing/runs/{run.id}/approve", json={"content_hash": run.content_hash}, headers=AUTH).json()
    assert result["status"] == "redeploy_failed"
    assert cluster.patches[-1] == original, "reverted to the exact pre-approval template"
    assert db.get(Incident, run.incident_id).deployment_status == "rolled_back"


def test_unknown_failure_is_left_to_a_human_with_its_diagnosis(client, healing):
    cluster = FakeCluster(evidence([pod(waiting_reason="", restarts=0, ready=True)]))
    _, run = run_to_validation(client, healing, cluster)
    assert run.status == "needs_human" and run.incident_id and not cluster.clones


def test_running_but_functionally_wrong_redeploy_is_reverted(client, healing):
    """Ready pods are not enough: a failed functional health check reverts the redeploy."""
    from backend.models.tables import Incident

    cluster = FakeCluster(evidence([pod(last_terminated_reason="OOMKilled")]), verification_passes=False)
    original = copy.deepcopy(cluster.state["template"])
    db, run = run_to_validation(client, healing, cluster)
    healing.Cluster = lambda: cluster
    result = client.post(f"/api/healing/runs/{run.id}/approve", json={"content_hash": run.content_hash}, headers=AUTH).json()
    assert result["status"] == "redeploy_failed" and "functional_health" in result["message"]
    assert cluster.patches[-1] == original
    incident = db.get(Incident, run.incident_id)
    assert incident.deployment_status == "rolled_back"
    from backend.services.incident_service import summary
    assert summary(incident)["trusted"] is False, "an unverified fix never becomes trusted knowledge"


def test_wrong_output_after_a_rollout_plans_a_rollback_even_with_ready_pods(healing):
    """HTTP 200 with the wrong answer is a broken release: a functional alert leads to rollback."""
    broken = template(image=DIGEST)
    revisions = [{"revision": 1, "template": template(image=OLD_DIGEST)}, {"revision": 2, "template": broken}]
    healthy_pod = pod(waiting_reason="", restarts=0, ready=True, last_terminated_reason="")
    quiet = evidence([healthy_pod], revisions, broken)
    assert healing.plan_remediation(quiet, {"summary": "x"}) is None, "ready pods and no failure signal: nothing to do"
    plan = healing.plan_remediation({**quiet, "alert": "NexoraLabAppIncorrect"}, {"summary": "wrong total"})
    assert plan["kind"] == "rollback" and plan["level"] == 2
    assert plan["template"]["spec"]["containers"][0]["image"] == OLD_DIGEST


def test_concurrent_alert_deliveries_open_one_run_not_two(client, healing):
    """Live finding: Alertmanager delivered the OOM and crash-loop groups concurrently and NEXORA opened
    two runs for one failure; the orphan then blocked every later detection of that Deployment."""
    import threading

    import backend.services.healing_service as module
    from backend.core.database import get_db
    from backend.main import app
    from backend.models.tables import HealingRun

    factory = app.dependency_overrides[get_db]
    meet = threading.Barrier(2, timeout=1)
    original = module._detect

    def racing(db, alerts, trigger, cluster):
        # Without serialization both deliveries pass this point together and both see no open run.
        try:
            meet.wait()
        except threading.BrokenBarrierError:
            pass  # serialized: the other delivery cannot arrive while this one holds the lock
        return original(db, alerts, trigger, cluster)

    cluster = FakeCluster(evidence([pod()]))

    def deliver(name):
        healing.detect(next(factory()), [{"labels": {"namespace": "nexora-chaos", "deployment": "shop", "alertname": name}}],
                       cluster=cluster)

    module._detect = racing
    try:
        threads = [threading.Thread(target=deliver, args=(n,)) for n in ("NexoraHealingOOMKilled", "NexoraHealingCrashLoop")]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
    finally:
        module._detect = original
    assert next(factory()).query(HealingRun).count() == 1


def test_stale_open_run_is_superseded_and_never_blocks_detection(client, healing):
    from datetime import datetime, timedelta, timezone

    from backend.core.database import get_db
    from backend.main import app
    from backend.models.tables import HealingRun

    db = next(app.dependency_overrides[get_db]())
    alert = [{"labels": {"namespace": "nexora-chaos", "deployment": "shop", "alertname": "NexoraHealingCrashLoop"}}]
    cluster = FakeCluster(evidence([pod()]))
    (first,) = healing.detect(db, alert, cluster=cluster)
    first.status = "awaiting_approval"
    db.commit()
    assert healing.detect(db, alert, cluster=cluster) == [], "a live open run absorbs a repeat alert"
    first.updated_at = datetime.now(timezone.utc) - timedelta(seconds=healing.STALE_SECONDS + 60)
    db.commit()
    (second,) = healing.detect(db, alert, cluster=cluster)
    db.refresh(first)
    assert first.status == "superseded" and second.id != first.id
    assert db.query(HealingRun).filter(HealingRun.status.in_(healing.OPEN)).count() == 1


def test_a_verified_heal_closes_sibling_runs(client, healing):
    from backend.models.tables import HealingRun

    cluster = FakeCluster(evidence([pod(last_terminated_reason="OOMKilled")]))
    db, run = run_to_validation(client, healing, cluster)
    sibling = HealingRun(trigger="alert", fingerprint=run.fingerprint, namespace=run.namespace, deployment=run.deployment,
                         alert="NexoraHealingCrashLoop", status="awaiting_approval")
    db.add(sibling)
    db.commit()
    healing.Cluster = lambda: cluster
    assert client.post(f"/api/healing/runs/{run.id}/approve", json={"content_hash": run.content_hash},
                       headers=AUTH).json()["status"] == "healed"
    db.refresh(sibling)
    assert sibling.status == "superseded" and f"#{run.id}" in sibling.message


def test_alert_for_a_replaced_pod_still_reaches_its_deployment(healing):
    """Live finding: the alert arrived after the crashing pod was replaced, so the owner lookup 404ed."""
    class Gone(FakeCluster):
        def owner_deployment(self, namespace, pod):
            raise RuntimeError("(404) pod not found")

    cluster = Gone(evidence([pod()]))
    assert healing.resolve_deployment(cluster, "nexora-chaos", "chaos-shop-64f884d4fc-shpzb") == "chaos-shop"

    class NoSuchDeployment(Gone):
        def deployment(self, namespace, name):
            raise RuntimeError("(404) deployment not found")

    assert healing.resolve_deployment(NoSuchDeployment(evidence([pod()])), "nexora-chaos", "x-64f884d4fc-shpzb") is None


def test_already_healthy_deployment_is_cleared_without_a_diagnosis(client, healing, monkeypatch):
    calls = []
    monkeypatch.setattr(healing, "diagnose", lambda *a, **k: calls.append(1))

    class Healthy(FakeCluster):
        def deployment(self, namespace, name):
            return {"metadata": {"generation": 1}, "spec": {"replicas": 1, "template": self.state["template"]},
                    "status": {"observedGeneration": 1, "replicas": 1, "updatedReplicas": 1, "readyReplicas": 1,
                               "availableReplicas": 1}}

    cluster = Healthy(evidence([pod(waiting_reason="", restarts=0, ready=True, last_terminated_reason="")]))
    _, run = run_to_validation(client, healing, cluster)
    assert run.status == "cleared" and calls == [] and not cluster.clones


def test_rollback_targets_the_last_verified_release_not_just_the_previous_one(healing):
    """Live finding: back-to-back bad releases made 'previous revision' another broken one, which
    isolated validation rightly refused. The watchdog's verified revision is the rollback target."""
    good = template(image=OLD_DIGEST)
    bad_a = template(image="example.com/chaos/app@sha256:" + "c" * 64)
    bad_b = template(image=DIGEST)
    revisions = [{"revision": 4, "template": good}, {"revision": 5, "template": bad_a}, {"revision": 6, "template": bad_b}]
    crash = evidence([pod()], revisions, bad_b)
    unverified = healing.plan_remediation(crash, {"summary": "x"})
    assert unverified["template"]["spec"]["containers"][0]["image"] == bad_a["spec"]["containers"][0]["image"]
    assert unverified["verified_target"] is False and "none verified yet" in unverified["summary"]
    verified = healing.plan_remediation({**crash, "verified_revision": 4}, {"summary": "x"})
    assert verified["template"]["spec"]["containers"][0]["image"] == OLD_DIGEST
    assert verified["verified_target"] is True and "last verified healthy release" in verified["summary"]


def test_alert_naming_a_missing_deployment_opens_no_run(client, healing):
    """Live finding: such an alert opened a run that then failed with a 404."""
    class Missing(FakeCluster):
        def deployment(self, namespace, name):
            if name == "matrix-probe":
                raise RuntimeError("(404) not found")
            return super().deployment(namespace, name)

    from backend.core.database import get_db
    from backend.main import app

    db = next(app.dependency_overrides[get_db]())
    cluster = Missing(evidence([pod()]))
    assert healing.detect(db, [{"labels": {"namespace": "nexora-chaos", "deployment": "matrix-probe",
                                           "alertname": "FailureMatrixDuplicate"}}], trigger="alert", cluster=cluster) == []
    assert len(healing.detect(db, [{"labels": {"namespace": "nexora-chaos", "deployment": "shop",
                                               "alertname": "NexoraHealingCrashLoop"}}], trigger="alert", cluster=cluster)) == 1
