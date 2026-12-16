"""Platform releases: last-verified rollback target (DEP-10) and recorded outcomes (DEP-11, CD-9).

The deploy script's own control flow is exercised with command doubles in test_ci_deploy_recovery.py; this file
covers the helper it calls (scripts/ci/platform_release.py) and the backend that keeps the history."""
import importlib.util
import json
import subprocess

import pytest

from backend.core.config import ROOT, settings
from tests.test_frontend import ui  # noqa: F401 (pytest fixture)

AUTH = {"Authorization": "Bearer test-secret"}
CURRENT = "example.com/nexora/platform@sha256:" + "b" * 64
VERIFIED = "example.com/nexora/platform@sha256:" + "e" * 64
OLDER = "example.com/nexora/platform@sha256:" + "d" * 64


def helper():
    spec = importlib.util.spec_from_file_location("platform_release", ROOT / "scripts/ci/platform_release.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def deployment(annotations=None, image=CURRENT, uid="uid-1"):
    return {"metadata": {"name": "nexora-backend", "uid": uid,
                         "annotations": {"deployment.kubernetes.io/revision": "7", **(annotations or {})}},
            "spec": {"selector": {"matchLabels": {"app": "nexora-backend"}},
                     "template": {"metadata": {"labels": {"app": "nexora-backend"}},
                                  "spec": {"containers": [{"name": "api", "image": image}]}}}}


def replicaset(revision, image, owner="nexora-backend", uid="uid-1"):
    return {"metadata": {"annotations": {"deployment.kubernetes.io/revision": str(revision)},
                         "ownerReferences": [{"kind": "Deployment", "name": owner, "uid": uid}]},
            "spec": {"template": {"metadata": {"labels": {"app": "nexora-backend", "pod-template-hash": f"h{revision}"}},
                                  "spec": {"containers": [{"name": "api", "image": image}]}}}}


MARKED = {"nexora.ai/verified-revision": "5", "nexora.ai/verified-image": VERIFIED,
          "nexora.ai/verified-commit": "e" * 40, "nexora.ai/verified-at": "2026-12-01T06:40:58Z"}


def test_rollback_targets_the_last_verified_release_not_the_previous_one():
    module = helper()
    sets = [replicaset(4, OLDER), replicaset(5, VERIFIED), replicaset(6, OLDER), replicaset(7, CURRENT)]
    template, target = module.rollback_target(deployment(MARKED), sets, "api")
    assert template["spec"]["containers"][0]["image"] == VERIFIED
    assert template["metadata"]["labels"] == {"app": "nexora-backend"}  # no pod-template-hash
    assert target == {"deployment": "nexora-backend", "kind": "verified", "image": VERIFIED, "revision": "5",
                      "commit_sha": "e" * 40, "note": "last verified revision 5 (verified 2026-12-01T06:40:58Z)"}


def test_a_renumbered_verified_replicaset_is_found_by_its_image():
    # A rollback that reuses a ReplicaSet gives it a new revision number; the verified image still identifies it.
    module = helper()
    template, target = module.rollback_target(deployment(MARKED), [replicaset(8, VERIFIED), replicaset(7, CURRENT)], "api")
    assert (target["kind"], target["revision"], template["spec"]["containers"][0]["image"]) == ("verified", "8", VERIFIED)


@pytest.mark.parametrize("annotations, sets, note", [
    ({}, [replicaset(6, OLDER), replicaset(7, CURRENT)], "no last-verified marker"),
    (MARKED, [replicaset(7, CURRENT)], "verified revision 5 is no longer kept by Kubernetes"),
    # A ReplicaSet with the right revision but another owner (or a recreated Deployment) is never restored.
    (MARKED, [replicaset(5, VERIFIED, owner="nexora-frontend"), replicaset(5, VERIFIED, uid="old-uid")],
     "verified revision 5 is no longer kept by Kubernetes"),
])
def test_without_a_usable_marker_the_previous_release_is_the_logged_fallback(annotations, sets, note):
    module = helper()
    current = deployment(annotations)
    template, target = module.rollback_target(current, sets, "api")
    assert template == current["spec"]["template"]
    assert (target["kind"], target["image"], target["revision"], target["note"]) == ("previous", CURRENT, "7", note)


def test_marked_revision_whose_image_differs_is_not_trusted():
    module = helper()
    _, target = module.rollback_target(deployment(MARKED), [replicaset(5, OLDER), replicaset(7, CURRENT)], "api")
    assert target["kind"] == "previous"


class Kubectl:
    """Records kubectl calls; answers from a fixed Deployment and ReplicaSet list."""

    def __init__(self, deployment=None, replicasets=(), exec_answer=None, fail=()):
        self.calls, self.inputs = [], []
        self.deployment, self.replicasets, self.exec_answer, self.fail = deployment, list(replicasets), exec_answer, fail

    def __call__(self, *args, stdin=None):
        self.calls.append(args)
        if stdin is not None:
            self.inputs.append(json.loads(stdin))
        out, code = "", 0
        if args[0] in self.fail:
            code = 1
        elif args[:2] == ("get", "deployment"):
            out, code = (json.dumps(self.deployment), 0) if self.deployment else ("", 1)
        elif args[:2] == ("get", "replicasets"):
            out = json.dumps({"items": self.replicasets})
        elif args[0] == "exec":
            out = self.exec_answer(json.loads(stdin)) if self.exec_answer else ""
        return subprocess.CompletedProcess(args, code, out, "")


def test_plan_writes_the_rollback_patch_and_says_which_target(tmp_path, monkeypatch, capsys):
    module = helper()
    fake = Kubectl(deployment(MARKED), [replicaset(5, VERIFIED), replicaset(7, CURRENT)])
    monkeypatch.setattr(module, "kubectl", fake)
    assert module.plan("nexora-backend", "api", tmp_path) == 0
    patch = json.loads((tmp_path / "nexora-backend.json").read_text())
    assert patch[0]["op"] == "replace" and patch[0]["path"] == "/spec/template"
    assert patch[0]["value"]["spec"]["containers"][0]["image"] == VERIFIED
    assert (tmp_path / "nexora-backend.image").read_text() == VERIFIED
    assert (tmp_path / "nexora-backend.commit").read_text() == "e" * 40
    assert ("get", "replicasets", "-l", "app=nexora-backend", "-o", "json") in fake.calls
    assert "rollback target is the last verified revision 5" in capsys.readouterr().out


def test_plan_on_first_installation_writes_nothing(tmp_path, monkeypatch):
    module = helper()
    monkeypatch.setattr(module, "kubectl", Kubectl(None))
    assert module.plan("nexora-backend", "api", tmp_path) == 0
    assert not list(tmp_path.iterdir())  # the deploy script then reports no_previous_template


def test_mark_verified_annotates_only_the_verified_image_without_a_rollout(monkeypatch):
    module = helper()
    fake = Kubectl(deployment())
    monkeypatch.setattr(module, "kubectl", fake)
    assert module.mark_verified("nexora-backend", "api", CURRENT, "c" * 40) == 0
    (annotate,) = [c for c in fake.calls if c[0] == "annotate"]
    assert annotate[:4] == ("annotate", "deployment", "nexora-backend", "--overwrite")
    values = dict(item.split("=", 1) for item in annotate[4:])
    assert values["nexora.ai/verified-revision"] == "7" and values["nexora.ai/verified-image"] == CURRENT
    assert values["nexora.ai/verified-commit"] == "c" * 40 and values["nexora.ai/verified-at"].endswith("Z")
    assert not [c for c in fake.calls if c[0] in ("patch", "apply", "rollout")]
    # A Deployment that is not running the verified image is never marked.
    fake = Kubectl(deployment(image=OLDER))
    monkeypatch.setattr(module, "kubectl", fake)
    assert module.mark_verified("nexora-backend", "api", CURRENT, "c" * 40) == 1
    assert not [c for c in fake.calls if c[0] == "annotate"]


def test_record_journals_and_resends_until_the_backend_has_it(tmp_path, monkeypatch, capsys):
    module = helper()
    monkeypatch.setattr(module, "JOURNAL", tmp_path / "journal/platform-releases.jsonl")
    (tmp_path / "nexora-backend.target").write_text(json.dumps(
        {"deployment": "nexora-backend", "kind": "verified", "revision": "5", "image": VERIFIED, "commit_sha": "e" * 40,
         "note": "x"}))
    # The backend is unreachable: the outcome stays in the journal, the deploy is unaffected.
    monkeypatch.setattr(module, "kubectl", Kubectl(fail=("exec",)))
    assert module.main(["record", str(tmp_path), "c" * 40, CURRENT, "2026-12-10T10:00:00Z", "1", "verified"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["platform_release"] == "rolled_back" and summary["recorded"] is False and summary["pending"] == 1
    # The next deploy sends both entries; each is then marked recorded and never sent again.
    fake = Kubectl(exec_answer=lambda entries: json.dumps([201] * len(entries)))
    monkeypatch.setattr(module, "kubectl", fake)
    assert module.main(["record", str(tmp_path), "d" * 40, CURRENT, "2026-12-10T11:00:00Z", "0", "not_required"]) == 0
    sent = fake.inputs[0]
    assert [e["result"] for e in sent] == ["rolled_back", "success"] and all("recorded" not in e for e in sent)
    assert sent[0]["rollback_target"] == [{"deployment": "nexora-backend", "kind": "verified", "revision": "5",
                                           "image": VERIFIED, "commit_sha": "e" * 40}]
    assert sent[1]["rollback_target"] == []
    exec_call = next(c for c in fake.calls if c[0] == "exec")
    assert exec_call[:6] == ("exec", "-i", "deploy/nexora-backend", "-c", "api", "--")
    assert "ADMIN_TOKEN" in exec_call[-1] and "ADMIN_TOKEN" not in json.dumps(sent)  # the token stays in the pod
    journal = [json.loads(line) for line in module.JOURNAL.read_text().splitlines()]
    assert [e["recorded"] for e in journal] == [True, True]
    fake = Kubectl(exec_answer=lambda entries: json.dumps([201] * len(entries)))
    monkeypatch.setattr(module, "kubectl", fake)
    module.main(["record", str(tmp_path), "f" * 40, CURRENT, "2026-12-10T12:00:00Z", "1", "not_required"])
    assert [e["commit_sha"] for e in fake.inputs[0]] == ["f" * 40]


def test_record_never_fails_the_deploy(tmp_path, monkeypatch, capsys):
    module = helper()
    monkeypatch.setattr(module, "JOURNAL", tmp_path / "file-not-dir" / "x.jsonl")
    (tmp_path / "file-not-dir").write_text("a file where the journal directory should be")
    monkeypatch.setattr(module, "kubectl", Kubectl(exec_answer=lambda entries: "not json"))
    assert module.main(["record", str(tmp_path), "c" * 40, CURRENT, "2026-12-10T10:00:00Z", "1", "rollback_failed"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["platform_release"] == "failed" and summary["recorded"] is False
    assert summary["journal"].startswith("not written")


def release(**overrides):
    body = {"commit_sha": "c" * 40, "image": CURRENT, "started_at": "2026-12-10T10:00:00Z",
            "finished_at": "2026-12-10T10:20:00Z", "result": "success", "recovery": "not_required", "exit_code": 0,
            "rollback_target": []}
    body.update(overrides)
    return body


ROLLED_BACK = release(result="rolled_back", recovery="verified", exit_code=1, rollback_target=[
    {"deployment": "nexora-backend", "kind": "verified", "revision": "5", "image": VERIFIED, "commit_sha": "e" * 40},
    {"deployment": "nexora-frontend", "kind": "previous", "revision": "9", "image": OLDER, "commit_sha": ""}])


def test_platform_release_history_is_authenticated_and_validated(client, monkeypatch):
    assert client.post("/api/platform-releases", json=release()).status_code == 401
    assert client.get("/api/platform-releases").status_code == 401
    monkeypatch.setattr(settings(), "access_users_json", json.dumps({"dev": {"token": "dev-token", "role": "developer"}}))
    developer = {"Authorization": "Bearer dev-token"}
    assert client.post("/api/platform-releases", json=release(), headers=developer).status_code == 403
    assert client.get("/api/platform-releases", headers=developer).status_code == 200
    for bad in [
        release(commit_sha="c" * 7),
        release(image="example.com/nexora/platform:latest"),  # digest-pinned only
        release(started_at="2026-12-10T10:00:00"),  # no timezone
        release(finished_at="2026-12-10T09:00:00Z"),  # before it started
        release(result="success", exit_code=1),
        release(result="rolled_back", exit_code=1, recovery="rollback_failed"),
        release(result="failed", exit_code=1, recovery="verified"),
        release(rollback_target=ROLLED_BACK["rollback_target"]),  # a success has no rollback
        release(result="failed", exit_code=1, token="x"),  # nothing outside the schema, e.g. a credential
        {**ROLLED_BACK, "rollback_target": [{**ROLLED_BACK["rollback_target"][0], "deployment": "ollama"}]},
    ]:
        assert client.post("/api/platform-releases", json=bad, headers=AUTH).status_code == 422, bad
    big = release(rollback_target=[{"deployment": "nexora-backend", "kind": "verified", "image": "x" * 20_000}])
    assert client.post("/api/platform-releases", json=big, headers=AUTH).status_code == 413


def test_platform_outcomes_are_recorded_once_and_shown_with_their_rollback_target(client):
    assert client.post("/api/platform-releases", json=release(), headers=AUTH).status_code == 201
    created = client.post("/api/platform-releases", json=ROLLED_BACK | {"commit_sha": "d" * 40,
                          "started_at": "2026-12-10T11:00:00Z", "finished_at": "2026-12-10T11:25:00Z"}, headers=AUTH)
    assert created.status_code == 201
    # Resent by a later deploy (the backend was unreachable the first time): one release, not two.
    again = client.post("/api/platform-releases", json=release(), headers=AUTH)
    assert again.status_code == 200 and again.json()["id"] == 1
    failed = release(commit_sha="f" * 40, started_at="2026-12-10T12:00:00Z", finished_at="2026-12-10T12:01:00Z",
                     result="failed", exit_code=1, recovery="rollback_failed",
                     rollback_target=[ROLLED_BACK["rollback_target"][0]])
    assert client.post("/api/platform-releases", json=failed, headers=AUTH).status_code == 201
    listing = client.get("/api/platform-releases", headers=AUTH).json()
    assert [(r["commit_sha"][0], r["result"], r["recovery"]) for r in listing] == [
        ("f", "failed", "rollback_failed"), ("d", "rolled_back", "recovered"), ("c", "success", "not_required")]
    newest, rolled, success = listing
    assert success["image_digest"] == "sha256:" + "b" * 64 and success["rollback_target"] == ""
    assert success["started_at"].startswith("2026-12-10T10:00:00") and success["finished_at"].startswith("2026-12-10T10:20")
    assert rolled["rollback_target"] == ("nexora-backend revision 5 (last verified, commit eeeeeeeeeeee); "
                                         "nexora-frontend revision 9 (previous; no verified marker)")
    assert "previous release for nexora-frontend: no last-verified marker" in rolled["rollback_reason"]
    # The same rows appear in the existing release and rollback history, as the platform target.
    history = client.get("/api/deployment-history", params={"environment": "platform"}, headers=AUTH).json()
    assert {(h["deployment_name"], h["environment"], h["status"]) for h in history} == {
        ("nexora-platform", "platform", "success"), ("nexora-platform", "platform", "rolled_back"),
        ("nexora-platform", "platform", "failed")}
    assert client.get("/api/deployment-history", params={"environment": "production"}, headers=AUTH).json() == []
    rollbacks = client.get("/api/rollback-history", headers=AUTH).json()
    assert {(r["deployment_name"], r["failed_revision"][0], r["status"]) for r in rollbacks} == {
        ("nexora-platform", "d", "recovered"), ("nexora-platform", "f", "rollback_failed")}


def test_platform_rows_never_count_as_a_staging_pass(client):
    from backend.core.database import get_db
    from backend.main import app
    from backend.services.environments import staging_pass

    assert client.post("/api/platform-releases", json=release(), headers=AUTH).status_code == 201
    db = next(app.dependency_overrides[get_db]())
    assert staging_pass(db, CURRENT) is None


def test_existing_history_migrates_to_platform_release_columns(tmp_path):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect, text

    from backend.core.migrations import HEAD, upgrade
    from backend.models.tables import Deployment

    engine = create_engine("sqlite:///" + str(tmp_path / "nexora.db"))
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    with engine.connect() as connection:
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "0009_multi_tenant_access")
    with engine.begin() as connection:
        columns = {c["name"] for c in inspect(connection).get_columns("deployments")}
        if "commit_sha" in columns:  # the baseline may create the current schema; rebuild the old one
            connection.execute(text("DROP INDEX IF EXISTS uq_deployments_platform_release"))  # 0013's index
            connection.execute(text("ALTER TABLE deployments DROP COLUMN commit_sha"))
            connection.execute(text("ALTER TABLE deployments DROP COLUMN started_at"))
        connection.execute(text("INSERT INTO deployments (namespace, deployment_name, image_reference, revision, status, "
                                "deployed_at) VALUES ('nexora', 'nexora-app', 'old:healthy', '3', 'healthy', "
                                "CURRENT_TIMESTAMP)"))
    upgrade(engine)
    assert HEAD == "0013_job_lifecycle"
    with engine.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD
        assert connection.execute(text("SELECT commit_sha, started_at, environment FROM deployments")).one() == (
            "", None, "production")
        assert {c.name for c in Deployment.__table__.columns} == {
            c["name"] for c in inspect(connection).get_columns("deployments")}
    engine.dispose()


def test_deploy_script_uses_the_verified_marker_and_records_every_started_release():
    vm = (ROOT / "deploy/gcp/deploy_on_vm.sh").read_text()
    # Targets are chosen before anything changes; the release is marked only after both verifications pass.
    assert vm.index("platform_release.py\" plan nexora-backend") < vm.index("changed=true")
    assert vm.index('verify_rollout.py" nexora-frontend "$PLATFORM_IMAGE" ui') < vm.index("mark-verified \"${pair%%:*}\"")
    assert vm.index("mark-verified \"${pair%%:*}\"") < vm.index("prune_images.py")
    # The outcome is recorded after the lease is released, before the final result line, and cannot fail the run.
    record = vm.index("platform_release.py\" record")
    assert vm.index('platform_lease.py" release') < record < vm.index("printf '{\"commit_sha\"")
    assert "|| echo 'WARNING platform release outcome not recorded' >&2" in vm
    # The lease, digest check and automatic rollback stay in place.
    assert "flock -w 600 9" in vm and "Digest-pinned images required" in vm
    assert 'verify_rollout.py" "$name" "$image" "$container" || recovery=$(worse "$recovery" rollback_failed)' in vm
    # The rollback is fenced and verified by the phased verifier before the digest/HTTP checks.
    assert vm.index('platform_lease.py" renew "$lease_holder"') < vm.index('platform_release.py" restore "$name"')
    assert vm.index('platform_release.py" restore "$name"') < vm.index('verify_recovery.py" "$name"')
    assert vm.index('verify_recovery.py" "$name"') < vm.index('verify_rollout.py" "$name" "$image"')


def test_recovery_page_shows_platform_release_history(ui):  # noqa: F811 (pytest fixture)
    from tests.test_frontend import clean, page

    signed_out = page("8_Rollback_History.py")
    clean(signed_out)
    assert any("Sign in to read the platform release history" in c.value for c in signed_out.caption)
    view = page("8_Rollback_History.py", token="test-secret")
    clean(view)
    assert any("No platform deploy has been recorded yet" in i.value for i in view.info)
    assert ui.client.post("/api/platform-releases", json=ROLLED_BACK, headers=AUTH).status_code == 201
    view = page("8_Rollback_History.py", token="test-secret")
    clean(view)
    assert "Platform release history" in [s.value for s in view.subheader]
    table = view.dataframe[-1].value
    assert list(table["result"]) == ["rolled_back"] and list(table["commit_sha"]) == ["c" * 40]
    assert "nexora-backend revision 5 (last verified" in list(table["rollback_target"])[0]
