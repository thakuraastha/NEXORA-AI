"""F8-8: Kubernetes Warning events, application log evidence and Argo CD status in incident correlation."""
from datetime import datetime, timedelta, timezone

AUTH = {"Authorization": "Bearer test-secret"}


def db_session():
    from backend.core.database import get_db
    from backend.main import app

    return next(app.dependency_overrides[get_db]())


def warning(name, kind="Pod", reason="BackOff", minutes=1.0, message="Back-off restarting failed container", count=1,
            type_="Warning"):
    at = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    return {"type": type_, "reason": reason, "message": message, "count": count, "lastTimestamp": at,
            "metadata": {"creationTimestamp": at}, "involvedObject": {"kind": kind, "name": name}}


class FakeCluster:
    """List-only stand-in for WatchdogCluster: Warning events per namespace and Argo CD Applications."""

    def __init__(self, events=None, applications=None):
        self.events, self.applications, self.listed = events or {}, applications or [], []

    def warning_events(self, namespace):
        self.listed.append(namespace)
        return list(self.events.get(namespace, []))

    def argocd_applications(self):
        return list(self.applications)


def chaos_warnings():
    return {
        "nexora-chaos": [
            warning("chaos-shop-64f884d4fc-shpzb"),
            warning("chaos-shop-64f884d4fc-x2k9p", count=3),  # another replica, same reason: same signal
            warning("chaos-shop-64f884d4fc", kind="ReplicaSet", reason="FailedCreate", message="quota exceeded"),
            warning("chaos-shop-64f884d4fc-shpzb", reason="Unhealthy", minutes=30),  # outside the window
            warning("chaos-shop-64f884d4fc-shpzb", reason="Pulled", type_="Normal"),  # not a warning
        ],
        "nexora": [warning("nexora-backend-5d8f7c9b4-q7w2e", reason="Unhealthy", message="Readiness probe failed")],
    }


# ----------------------------------------------------------------------------- Kubernetes Warning events


def test_warning_events_correlate_to_the_owning_deployment_deduplicate_and_resolve(client):
    from backend.models.tables import HealingRun, Incident, OperationalEvent
    from backend.services import watchdog

    db, cluster = db_session(), FakeCluster(chaos_warnings())
    watchdog.cycle(db, {"kubernetes_events"}, cluster=cluster)  # the real escalate: signals must not use it
    assert set(cluster.listed) == {"nexora", "nexora-chaos"}, "platform and self-healing namespaces"
    events = db.query(OperationalEvent).filter_by(kind="kubernetes_warning").all()
    assert {e.correlation_key for e in events} == {"nexora-chaos/chaos-shop", "nexora/nexora-backend"}
    assert len(events) == 3, "two replicas with the same reason are one signal; old and Normal events are ignored"
    backoff = next(e for e in events if e.evidence_json["reason"] == "BackOff")
    assert backoff.evidence_json["count"] == 4 and len(backoff.evidence_json["objects"]) == 2
    replicaset = next(e for e in events if e.evidence_json["kind"] == "ReplicaSet")
    assert replicaset.correlation_key == "nexora-chaos/chaos-shop", "ReplicaSet hash suffix stripped"
    # Signals, not escalations: no incident, no self-healing run, nothing recovered.
    assert db.query(Incident).count() == 0 and db.query(HealingRun).count() == 0
    assert all(e.status == "firing" and e.incident_id is None and e.healing_run_id is None and e.attempts == 0
               for e in events)

    watchdog.cycle(db, {"kubernetes_events"}, cluster=cluster)
    db.expire_all()
    assert db.query(OperationalEvent).filter_by(kind="kubernetes_warning").count() == 3, "repeats deduplicate"
    db.refresh(backoff)
    assert backoff.occurrences == 2

    cluster.events["nexora-chaos"] = []
    watchdog.cycle(db, {"kubernetes_events"}, cluster=cluster)
    db.expire_all()
    statuses = {e.correlation_key: e.status for e in db.query(OperationalEvent).filter_by(kind="kubernetes_warning")}
    assert statuses == {"nexora-chaos/chaos-shop": "resolved", "nexora/nexora-backend": "firing"}, \
        "a warning that stopped appearing is resolved"
    assert db.query(Incident).count() == 0


def test_warning_events_are_bounded_to_the_most_recent(client):
    from backend.models.tables import OperationalEvent
    from backend.services import watchdog

    many = [warning(f"app{i}-5d8f7c9b4-x2k9p", minutes=i * 0.1) for i in range(watchdog.EVENT_LIMIT + 10)]
    db = db_session()
    summary = watchdog.cycle(db, {"kubernetes_events"}, cluster=FakeCluster({"nexora-chaos": many}))
    keys = {e.correlation_key for e in db.query(OperationalEvent).filter_by(kind="kubernetes_warning")}
    assert summary["kubernetes_events"] == len(keys) == watchdog.EVENT_LIMIT == 50
    assert "nexora-chaos/app0" in keys and "nexora-chaos/app59" not in keys, "the most recent are kept"


def test_a_warning_joins_the_open_incident_of_its_workload_and_leaves_when_it_closes(client):
    from backend.models.tables import Incident, OperationalEvent
    from backend.services import alert_service, watchdog

    db = db_session()
    down = {"status": "firing", "fingerprint": "d", "startsAt": "2026-12-01T00:00:00Z",
            "labels": {"alertname": "NexoraEndpointDown", "severity": "critical", "namespace": "nexora",
                       "deployment": "nexora-backend"}, "annotations": {"summary": "backend down"}}
    alert_service.ingest(db, [down])
    incident = db.query(Incident).one()
    cluster = FakeCluster(chaos_warnings())
    watchdog.cycle(db, {"kubernetes_events"}, cluster=cluster)
    joined = db.query(OperationalEvent).filter_by(kind="kubernetes_warning", correlation_key="nexora/nexora-backend").one()
    assert joined.incident_id == incident.id and db.query(Incident).count() == 1, "joins; never a second incident"

    overview = client.get("/api/operations/overview", headers=AUTH).json()
    (group,) = overview["incidents"]
    assert group["correlation_key"] == "nexora/nexora-backend" and group["incident_id"] == incident.id
    assert {s["kind"] for s in group["signals"]} == {"NexoraEndpointDown", "kubernetes_warning"}
    assert group["evidence"]["from"] == f"incident/{incident.id}"
    assert [g["correlation_key"] for g in overview["unattached_signals"]] == ["nexora-chaos/chaos-shop"], \
        "warnings with nothing to join are listed apart, not as an incident"

    # The alert resolves: the warning no longer borrows the closed incident, and a new alert for the
    # workload is not pulled into the old one through the lingering warning.
    alert_service.ingest(db, [{**down, "status": "resolved", "endsAt": "2026-12-01T00:05:00Z"}])
    watchdog.cycle(db, {"kubernetes_events"}, cluster=cluster)
    db.refresh(joined)
    assert joined.status == "firing" and joined.incident_id is None
    assert alert_service.open_peer(db, joined) is None


def test_the_operations_view_shows_the_healing_runs_collected_events_and_logs(client):
    from backend.models.tables import HealingRun, OperationalEvent
    from backend.services import watchdog

    db = db_session()
    log = "\n".join(f"line {i}" for i in range(40)) + "\nKeyError: 'price'\npassword=hunter2"
    run = HealingRun(fingerprint="f" * 64, namespace="nexora-chaos", deployment="chaos-shop", status="awaiting_approval",
                     evidence_json={"events": [{"type": "Warning", "reason": "BackOff", "object": "chaos-shop-64f884d4fc-shpzb",
                                                "message": "Back-off restarting failed container"}],
                                    "logs": [{"pod": "chaos-shop-64f884d4fc-shpzb", "previous": True, "text": log}],
                                    "diagnosis": {"summary": "KeyError in the price lookup"}})
    db.add(run)
    db.flush()
    db.add(OperationalEvent(source="alertmanager", kind="NexoraHealingCrashLoop", key="k" * 64, severity="critical",
                            correlation_key="nexora-chaos/chaos-shop", summary="crash loop", healing_run_id=run.id))
    db.commit()
    watchdog.cycle(db, {"kubernetes_events"}, cluster=FakeCluster(chaos_warnings()))
    assert {e.healing_run_id for e in db.query(OperationalEvent).filter_by(correlation_key="nexora-chaos/chaos-shop")} == {run.id}

    overview = client.get("/api/operations/overview", headers=AUTH).json()
    group = next(g for g in overview["incidents"] if g["correlation_key"] == "nexora-chaos/chaos-shop")
    assert group["healing_run_id"] == run.id and len(group["signals"]) == 3
    evidence = group["evidence"]
    assert evidence["from"] == f"healing_run/{run.id}" and evidence["events"][0]["reason"] == "BackOff"
    (excerpt,) = evidence["logs"]
    assert "KeyError: 'price'" in excerpt["excerpt"] and "line 0\n" not in excerpt["excerpt"], "a bounded tail"
    assert "hunter2" not in excerpt["excerpt"], "the excerpt is redacted"
    assert evidence["diagnosis"] == "KeyError in the price lookup"


def test_resolved_signals_do_not_move_mttr(client):
    from backend.models.tables import OperationalEvent
    from backend.services.reliability import reliability

    db = db_session()
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)
    db.add(OperationalEvent(source="watchdog", kind="kubernetes_warning", key="w" * 64, correlation_key="a/b",
                            status="resolved", started_at=start, resolved_at=start + timedelta(hours=1)))
    db.add(OperationalEvent(source="alertmanager", kind="KubePodCrashLooping", key="a" * 64, correlation_key="a/b",
                            status="resolved", started_at=start, resolved_at=start + timedelta(minutes=5)))
    db.commit()
    assert reliability(db)["mttr_seconds"] == 300


# ----------------------------------------------------------------------------- Argo CD


def application(name, sync="Synced", health="Healthy", resources=()):
    return {"metadata": {"name": name, "namespace": "argocd"},
            "status": {"sync": {"status": sync, "revision": "a" * 40}, "health": {"status": health},
                       "resources": list(resources)}}


def test_argocd_out_of_sync_and_degraded_applications_are_recorded_and_resolved(client):
    from backend.models.tables import HealingRun, Incident, OperationalEvent
    from backend.services import watchdog

    drift = {"kind": "ConfigMap", "namespace": "monitoring", "name": "alerts", "status": "OutOfSync"}
    cluster = FakeCluster(applications=[application("nexora-cluster-config", sync="OutOfSync", resources=[drift]),
                                        application("shop", health="Degraded"), application("fine")])
    db = db_session()
    watchdog.cycle(db, {"argocd"}, cluster=cluster)
    watchdog.cycle(db, {"argocd"}, cluster=cluster)
    events = {e.kind: e for e in db.query(OperationalEvent).all()}
    assert set(events) == {"argocd_out_of_sync", "argocd_degraded"}
    out = events["argocd_out_of_sync"]
    assert out.correlation_key == "argocd/nexora-cluster-config" and out.occurrences == 2, "deduplicated"
    assert out.evidence_json["resources"] == [{**drift, "health": None}]
    assert events["argocd_degraded"].correlation_key == "argocd/shop"
    assert db.query(Incident).count() == 0 and db.query(HealingRun).count() == 0, "Argo CD owns drift; NEXORA only reads"

    cluster.applications = [application("nexora-cluster-config"), application("shop")]
    watchdog.cycle(db, {"argocd"}, cluster=cluster)
    db.expire_all()
    assert {e.status for e in db.query(OperationalEvent).all()} == {"resolved"}


def test_argocd_check_is_silent_when_the_crd_is_absent(client, monkeypatch):
    from kubernetes import client as k8s
    from kubernetes.client.exceptions import ApiException

    from backend.models.tables import OperationalEvent
    from backend.services import watchdog
    from backend.services.kubernetes_service import WatchdogCluster

    status = [404]

    class CustomObjects:
        def __init__(self, api_client):
            pass

        def list_namespaced_custom_object(self, *args, **kwargs):
            raise ApiException(status=status[0], reason="Not Found")

    monkeypatch.setattr(k8s, "CustomObjectsApi", CustomObjects)
    cluster = WatchdogCluster.__new__(WatchdogCluster)  # no cluster connection; only the CRD lookup runs
    cluster.api_client = None
    db = db_session()
    assert cluster.argocd_applications() == []
    assert watchdog.cycle(db, {"argocd"}, cluster=cluster)["argocd"] == 0, "no error"
    assert db.query(OperationalEvent).count() == 0, "no event"
    status[0] = 403  # a real failure (e.g. missing RBAC) is not mistaken for "no Argo CD"
    assert watchdog.cycle(db, {"argocd"}, cluster=cluster)["argocd"] is None


# ----------------------------------------------------------------------------- RBAC


def test_the_backend_service_account_may_list_what_the_new_checks_read():
    """The checks only list. The grants already exist in the manifests the deploy applies: events in the
    platform namespace (rbac.yaml) and the self-healing namespace (chaos/lab.yaml), Applications in argocd
    (gitops/application.yaml). Fail here if one is dropped, rather than silently in the cluster."""
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[1] / "kubernetes"
    docs = [d for f in ("rbac.yaml", "chaos/lab.yaml", "gitops/application.yaml")
            for d in yaml.safe_load_all((root / f).read_text()) if d]
    roles = {(d["metadata"]["namespace"], d["metadata"]["name"]): d["rules"] for d in docs if d["kind"] == "Role"}
    bound = {(d["metadata"]["namespace"], d["roleRef"]["name"]) for d in docs if d["kind"] == "RoleBinding"
             and {"kind": "ServiceAccount", "name": "nexora-deployer", "namespace": "nexora"} in d["subjects"]}

    def may_list(namespace, group, resource):
        return any(group in rule["apiGroups"] and resource in rule["resources"] and "list" in rule["verbs"]
                   for key, rules in roles.items() if key[0] == namespace and key in bound for rule in rules)

    assert may_list("nexora", "", "events") and may_list("nexora-chaos", "", "events")
    assert may_list("argocd", "argoproj.io", "applications")


class ReadinessCluster(FakeCluster):
    def __init__(self, events, readiness):
        super().__init__(events)
        self.readiness = readiness

    def pod_readiness(self, namespace):
        return dict(self.readiness.get(namespace, {}))


def test_probe_failures_of_pods_that_are_gone_or_ready_again_are_not_current_signals(client):
    from backend.models.tables import OperationalEvent
    from backend.services import watchdog

    events = {"nexora": [
        warning("nexora-backend-old-aaaaa", reason="Unhealthy", minutes=3, message="Readiness probe failed"),   # pod gone
        warning("nexora-frontend-new-bbbbb", reason="Unhealthy", minutes=4, message="Readiness probe failed"),  # Ready again
        warning("chaos-api-ccccc-ddddd", reason="Unhealthy", minutes=0.5, message="Liveness probe failed"),     # just failed
        warning("stuck-api-eeeee-fffff", reason="Unhealthy", minutes=5, message="Readiness probe failed"),      # still not Ready
    ]}
    readiness = {"nexora": {"nexora-frontend-new-bbbbb": True, "chaos-api-ccccc-ddddd": True, "stuck-api-eeeee-fffff": False}}
    db = db_session()
    watchdog.cycle(db, {"kubernetes_events"}, cluster=ReadinessCluster(events, readiness))
    shown = {e.summary.split(" on ")[1].split(":")[0] for e in db.query(OperationalEvent).filter_by(kind="kubernetes_warning")}
    assert shown == {"pod/chaos-api-ccccc-ddddd", "pod/stuck-api-eeeee-fffff"}


def test_recorded_alerts_resolve_when_prometheus_no_longer_has_them(client):
    from backend.models.tables import OperationalEvent
    from backend.services import watchdog

    db = db_session()
    for name, labels in [("NexoraWatchdogCheckFailing", {"check": "ci"}), ("NexoraWatchdogCheckFailing", {"check": "argocd"}),
                         ("NexoraRolloutAborted", {"rollout": "bluegreen-shop"})]:
        db.add(OperationalEvent(source="alertmanager", kind=name, key=name + str(labels), correlation_key="nexora/x",
                                severity="warning", summary=name, status="firing",
                                labels_json={"alertname": name, "prometheus": "monitoring/p", **labels}))
    db.commit()
    still = [{"state": "firing", "labels": {"alertname": "NexoraWatchdogCheckFailing", "check": "argocd"}},
             {"state": "firing", "labels": {"alertname": "Watchdog"}}]
    watchdog.cycle(db, {"alert_records"}, alerts=still)
    open_ = {(e.kind, e.labels_json.get("check") or e.labels_json.get("rollout"))
             for e in db.query(OperationalEvent).filter(OperationalEvent.status != "resolved")}
    assert open_ == {("NexoraWatchdogCheckFailing", "argocd")}


def test_alert_records_are_kept_when_prometheus_cannot_be_read(client, monkeypatch):
    from backend.models.tables import OperationalEvent
    from backend.services import watchdog

    db = db_session()
    db.add(OperationalEvent(source="alertmanager", kind="NexoraConfigDrift", key="drift", correlation_key="argocd/x",
                            severity="warning", summary="drift", status="firing", labels_json={"alertname": "NexoraConfigDrift"}))
    db.commit()

    def unreachable(*args, **kwargs):
        raise OSError("Prometheus down")

    monkeypatch.setattr("httpx.get", unreachable)
    watchdog.cycle(db, {"alert_records"})
    assert db.query(OperationalEvent).filter_by(key="drift").one().status == "firing"


def test_healing_success_counts_only_runs_that_reached_a_decision(client):
    from datetime import datetime, timezone

    from backend.models.tables import HealingRun
    from backend.services.reliability import reliability

    db = db_session()
    moment = datetime.now(timezone.utc)
    for index, status in enumerate(["healed", "healed", "healed", "needs_human", "superseded", "cleared",
                                    "skipped_baseline", "validating"]):
        db.add(HealingRun(fingerprint=f"f{index}", namespace="nexora-chaos", deployment="chaos-shop", status=status,
                          detected_at=moment, resolved_at=moment))
    db.commit()
    figures = reliability(db)
    assert (figures["healed"], figures["healing_runs"], figures["healing_runs_total"]) == (3, 4, 8)
    assert figures["healing_success_rate"] == 0.75
    assert figures["healing_not_decided"] == {"superseded": 1, "cleared": 1, "skipped_baseline": 1, "validating": 1}


def test_an_incident_whose_signal_ended_is_cleared_or_healed_not_unresolved(client):
    from backend.models.tables import HealingRun, Incident, OperationalEvent

    db = db_session()
    rows = [Incident(signature=f"s{i}", signal="x", summary=f"incident {i}") for i in range(3)]
    db.add_all(rows)
    db.flush()
    db.add(OperationalEvent(source="watchdog", kind="ci_failed", key="k1", correlation_key="ci/x", summary="ci",
                            status="resolved", incident_id=rows[0].id))
    db.add(OperationalEvent(source="watchdog", kind="ci_failed", key="k2", correlation_key="ci/y", summary="ci",
                            status="open", incident_id=rows[1].id))
    db.add(HealingRun(fingerprint="h", namespace="nexora-chaos", deployment="chaos-shop", status="healed",
                      incident_id=rows[2].id))
    db.commit()
    shown = {row["incident_id"]: row["outcome"] for row in client.get("/api/incidents", headers=AUTH).json()}
    assert shown[rows[0].id] == "cleared: the failure signal stopped"
    assert shown[rows[1].id] == "unresolved", "a failure still open is never shown as ended"
    assert shown[rows[2].id] == "healed: self-healing verified the recovery"
