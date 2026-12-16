"""Platform deploy fencing helpers: the Lease (renew, fence claim, precondition release, dead-holder takeover),
the fenced rollback and its outcomes, interruption detection, the phased verification of a restore, and the
backend record of the new outcomes. The deploy script itself runs in test_ci_deploy_recovery.py."""
import importlib.util
import json
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from backend.core.config import ROOT
from tests.rollout_fixtures import converged, rolling, terminated, waiting
from tests.test_platform_release_history import AUTH, CURRENT, release

HOLDER = "cloud-platform:" + "c" * 40 + ":1-1"


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"scripts/ci/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def done(code=0, out="", err=""):
    return subprocess.CompletedProcess([], code, out, err)


class Cluster:
    """kubectl double for one Lease and named Deployments, with uid/resourceVersion/test-op semantics."""

    def __init__(self, lease=None, deployments=None):
        self.lease, self.deployments, self.calls = lease, deployments or {}, []

    def __call__(self, *args, stdin=None):
        self.calls.append((args, stdin))
        if args[:2] == ("get", "lease"):
            return done(out=json.dumps(self.lease)) if self.lease else done(1, err="NotFound")
        if args[0] == "replace":
            body = json.loads(stdin)
            if self.lease is None or body["metadata"]["resourceVersion"] != self.lease["metadata"]["resourceVersion"]:
                return done(1, err="Conflict")
            body["metadata"].update(uid=self.lease["metadata"]["uid"],
                                    resourceVersion=str(int(self.lease["metadata"]["resourceVersion"]) + 1))
            self.lease = body
            return done(out="lease/x")
        if args[0] == "delete" and "--raw" in args:
            pre = json.loads(stdin)["preconditions"]
            if self.lease is None:
                return done(1, err="NotFound")
            if pre != {"uid": self.lease["metadata"]["uid"], "resourceVersion": self.lease["metadata"]["resourceVersion"]}:
                return done(1, err="Conflict: Precondition failed")
            self.lease = None
            return done()
        if args[:2] == ("get", "deployment"):
            found = self.deployments.get(args[2])
            return done(out=json.dumps(found)) if found else done(1, err="NotFound")
        if args[:2] == ("patch", "deployment"):
            doc = self.deployments[args[2]]
            ops = json.loads(args[args.index("-p") + 1]) if "-p" in args else json.loads(
                open(args[args.index("--patch-file") + 1]).read())
            for op in ops:
                parts = [p.replace("~1", "/").replace("~0", "~") for p in op["path"].split("/")[1:]]
                target = doc
                for part in parts[:-1]:
                    target = target.setdefault(part, {})
                if op["op"] == "test" and target.get(parts[-1], object()) != op["value"]:
                    return done(1, err="the server rejected our request due to an error in our request")
            for op in ops:
                parts = [p.replace("~1", "/").replace("~0", "~") for p in op["path"].split("/")[1:]]
                target = doc
                for part in parts[:-1]:
                    target = target.setdefault(part, {})
                if op["op"] in ("add", "replace"):
                    target[parts[-1]] = op["value"]
            doc["metadata"]["resourceVersion"] = str(int(doc["metadata"]["resourceVersion"]) + 1)
            return done()
        if args[0] == "exec":
            return done(out=json.dumps([201] * len(json.loads(stdin))))
        raise AssertionError(f"unexpected kubectl {args}")


def lease(holder=HOLDER, age=0, duration=3300, version="7"):
    stamp = (datetime.now(timezone.utc) - timedelta(seconds=age)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return {"apiVersion": "coordination.k8s.io/v1", "kind": "Lease",
            "metadata": {"name": "nexora-operation-lock", "uid": "uid-1", "resourceVersion": version},
            "spec": {"holderIdentity": holder, "leaseDurationSeconds": duration, "acquireTime": stamp,
                     "renewTime": stamp}}


def deployment(name="nexora-backend", generation=7, fence=None, holder=HOLDER):
    annotations = {"deployment.kubernetes.io/revision": "5"}
    if fence is not None:
        annotations.update({"nexora.io/fence": str(fence), "nexora.io/fence-holder": holder})
    return {"metadata": {"name": name, "generation": generation, "resourceVersion": "40", "annotations": annotations},
            "spec": {"template": {"spec": {"containers": [{"name": "api", "image": CURRENT}]}}}}


# ----------------------------------------------------------------------------- Lease


def test_release_deletes_only_the_lease_it_read_with_preconditions(monkeypatch):
    module = load("platform_lease")
    cluster = Cluster(lease())
    monkeypatch.setattr(module, "kubectl", cluster)
    assert module.release(HOLDER) == {"lease": "released", "holder": HOLDER}
    (call,) = [c for c in cluster.calls if c[0][0] == "delete"]
    assert json.loads(call[1])["preconditions"] == {"uid": "uid-1", "resourceVersion": "7"}


def test_release_after_a_takeover_between_read_and_delete_keeps_the_new_lease(monkeypatch):
    module = load("platform_lease")
    cluster = Cluster(lease())
    real = cluster.__call__

    def takeover_after_read(*args, stdin=None):
        answer = real(*args, stdin=stdin)
        if args[:2] == ("get", "lease"):
            cluster.lease = lease("other-run", version="8")  # replaced between our read and our delete
        return answer

    monkeypatch.setattr(module, "kubectl", takeover_after_read)
    assert module.release(HOLDER)["lease"] == "held_by_other"
    assert cluster.lease["spec"]["holderIdentity"] == "other-run"


def test_renew_proves_ownership_and_exits_fenced_when_lost(monkeypatch):
    module = load("platform_lease")
    cluster = Cluster(lease(age=600))
    monkeypatch.setattr(module, "kubectl", cluster)
    assert module.renew(HOLDER)["lease"] == "renewed"
    assert cluster.lease["metadata"]["resourceVersion"] == "8"
    assert cluster.lease["spec"]["acquireTime"] != cluster.lease["spec"]["renewTime"]  # acquire time kept
    for lost in (lease("other-run"), lease(age=4000), None):
        monkeypatch.setattr(module, "kubectl", Cluster(lost))
        with pytest.raises(SystemExit) as fenced:
            module.renew(HOLDER)
        assert fenced.value.code == module.FENCED


def test_fence_claims_the_next_token_on_each_deployment(tmp_path, monkeypatch):
    module = load("platform_lease")
    cluster = Cluster(lease(), {"nexora-backend": deployment(fence=4, holder="old"),
                                "nexora-frontend": deployment("nexora-frontend")})
    monkeypatch.setattr(module, "kubectl", cluster)
    assert module.fence(HOLDER, tmp_path, ["nexora-backend", "nexora-frontend", "absent"])["fence"] == {
        "nexora-backend": 5, "nexora-frontend": 1}
    assert (tmp_path / "nexora-backend.fence").read_text() == "5"
    assert cluster.deployments["nexora-backend"]["metadata"]["annotations"]["nexora.io/fence-holder"] == HOLDER
    claim = next(json.loads(c[0][c[0].index("-p") + 1]) for c in cluster.calls if c[0][0] == "patch")
    assert claim[0] == {"op": "test", "path": "/metadata/resourceVersion", "value": "40"}


def test_a_live_lease_is_taken_over_only_from_a_holder_proven_dead(monkeypatch, capsys):
    module = load("platform_lease")
    cluster = Cluster(lease("cloud-platform:dead:1-1"))
    cluster.lease_create_fails = True
    real = cluster.__call__

    def kubectl(*args, stdin=None):
        if args[0] == "create":
            return done(1, err="AlreadyExists")
        return real(*args, stdin=stdin)

    monkeypatch.setattr(module, "kubectl", kubectl)
    with pytest.raises(SystemExit) as busy:
        module.acquire("new-run")
    assert busy.value.code == module.BUSY
    assert module.acquire("new-run", dead=("cloud-platform:dead:1-1",))["took_over_dead"] == "cloud-platform:dead:1-1"
    assert cluster.lease["spec"]["holderIdentity"] == "new-run"


# ----------------------------------------------------------------------------- fenced rollback


def state_for(tmp_path, generation="7", token="3"):
    (tmp_path / "nexora-backend.json").write_text(json.dumps(
        [{"op": "replace", "path": "/spec/template", "value": {"spec": {"containers": [{"name": "api", "image": "old"}]}}}]))
    (tmp_path / "nexora-backend.generation").write_text(generation)
    (tmp_path / "nexora-backend.fence").write_text(token)
    return tmp_path


@pytest.mark.parametrize("live, code, image", [
    (deployment(generation=7, fence=3), 0, "old"),  # still ours: restored
    (deployment(generation=8, fence=3), 3, CURRENT),  # someone deployed over it: superseded, left alone
    (deployment(generation=7, fence=4, holder="other"), 4, CURRENT),  # another operation owns it: fenced out
])
def test_restore_applies_only_to_this_runs_own_deployment(tmp_path, monkeypatch, live, code, image):
    module = load("platform_release")
    cluster = Cluster(deployments={"nexora-backend": live})
    monkeypatch.setattr(module, "kubectl", cluster)
    assert module.restore("nexora-backend", state_for(tmp_path), HOLDER) == code
    assert live["spec"]["template"]["spec"]["containers"][0]["image"] == image


def test_mark_verified_refuses_a_deployment_this_run_no_longer_owns(tmp_path, monkeypatch):
    module = load("platform_release")
    state_for(tmp_path)
    monkeypatch.setenv("NEXORA_FENCE_STATE", str(tmp_path))
    monkeypatch.setenv("NEXORA_FENCE_HOLDER", HOLDER)
    live = deployment(fence=4, holder="other")
    cluster = Cluster(deployments={"nexora-backend": live})
    monkeypatch.setattr(module, "kubectl", cluster)
    assert module.mark_verified("nexora-backend", "api", CURRENT, "c" * 40) == 1
    assert not [c for c in cluster.calls if c[0][0] == "annotate"]


# ----------------------------------------------------------------------------- interruption


def test_an_unfinished_started_entry_is_recorded_interrupted_with_what_runs(tmp_path, monkeypatch, capsys):
    module = load("platform_release")
    monkeypatch.setattr(module, "JOURNAL", tmp_path / "journal.jsonl")
    module.write_journal([{"phase": "started", "commit_sha": "d" * 40, "image": CURRENT,
                           "started_at": "2026-12-15T10:00:00Z", "holder": "dead-run", "finished": False}])
    cluster = Cluster(deployments={"nexora-backend": deployment()})
    monkeypatch.setattr(module, "kubectl", cluster)
    assert module.main(["interrupted", str(tmp_path)]) == 0
    assert (tmp_path / "dead-holders").read_text() == "dead-run\n"
    journal = module.read_journal()
    assert journal[0]["finished"] is True
    assert journal[1]["result"] == "interrupted" and journal[1]["recorded"] is True
    assert journal[1]["observed"] == [{"deployment": "nexora-backend", "image": CURRENT, "revision": "5"}]
    (sent,) = [json.loads(c[1]) for c in cluster.calls if c[0][0] == "exec"]
    assert [e["result"] for e in sent] == ["interrupted"]  # the started marker itself is never sent
    assert not [c for c in cluster.calls if c[0][0] in ("patch", "apply", "rollout")]  # never redeployed


def test_interrupted_and_stopped_rollbacks_are_recorded_by_the_backend(client):
    interrupted = release(result="interrupted", recovery="interrupted", exit_code=None, observed=[
        {"deployment": "nexora-backend", "image": CURRENT, "revision": "5"}])
    response = client.post("/api/platform-releases", json=interrupted, headers=AUTH)
    assert response.status_code == 201, response.text
    assert response.json()["recovery"] == "interrupted" and "nothing was redeployed" in response.json()["rollback_reason"]
    superseded = release(result="failed", recovery="superseded_by_newer_deployment", exit_code=1,
                         started_at="2026-12-10T11:00:00Z", finished_at="2026-12-10T11:20:00Z")
    response = client.post("/api/platform-releases", json=superseded, headers=AUTH)
    assert response.status_code == 201 and response.json()["recovery"] == "superseded_by_newer_deployment"
    for bad in (release(result="interrupted", recovery="interrupted", exit_code=1),
                release(result="failed", recovery="interrupted", exit_code=None),
                release(result="success", exit_code=None)):
        assert client.post("/api/platform-releases", json=bad, headers=AUTH).status_code == 422


# ----------------------------------------------------------------------------- verified restore


def test_restore_verification_uses_the_phased_verifier(monkeypatch, capsys):
    module = load("verify_recovery")
    monkeypatch.setenv("NEXORA_RECOVERY_STABILIZATION", "0")
    clock = iter(range(0, 10_000, 5))
    ok = converged()
    crash = rolling(state=waiting("CrashLoopBackOff", "back-off"), started=False, ready=False, restarts=3,
                    last_state=terminated("Error", 1))

    class Observer:
        def __init__(self, snapshot):
            self.snapshot = snapshot

        def rollout_snapshot(self, name):
            return self.snapshot

    tick = dict(clock=lambda: next(clock), sleep=lambda s: None)
    assert module.main(["nexora-app"], Observer(ok), **tick) == 0
    assert module.main(["nexora-app"], Observer(crash), **tick) == 1
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["class"] == "crash_loop_backoff"


def test_restore_snapshot_reads_what_the_classifier_needs():
    module = load("verify_recovery")
    calls = []

    def read(*args):
        calls.append(args)
        if args[1] == "deployment":
            return converged()["deployment"]
        return {"items": []}

    snap = module.snapshot("nexora-app", read)
    assert set(snap) == {"deployment", "replica_sets", "pods", "events", "errors"}
    assert ("get", "pods", "-l", "app=nexora-app") in calls
