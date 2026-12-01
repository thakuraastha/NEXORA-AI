"""Bounded image retention on the K3s node: only unreferenced NEXORA images are removed."""
import importlib.util
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("prune_images", ROOT / "deploy/gcp/prune_images.py")
prune = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prune)

REG = "asia-south1-docker.pkg.dev/p/nexora"
CURRENT, ROLLBACK, STALE, VALID_OLD = ("sha256:" + c * 64 for c in "abcd")


def image(repo, digest, size=700_000_000, ident=None):
    return {"id": ident or "sha256:" + digest[-8:] * 8, "repoDigests": [f"{repo}@{digest}"], "repoTags": [], "size": str(size)}


CACHED = [image(f"{REG}/platform", CURRENT), image(f"{REG}/platform", ROLLBACK), image(f"{REG}/platform", STALE),
          image(f"{REG}/validation", VALID_OLD, 100_000_000), image("docker.io/grafana/grafana", STALE, 1)]
WORKLOADS = {"items": [
    {"kind": "Pod", "spec": {"containers": [{"image": f"{REG}/platform@{CURRENT}"}]}},
    # An old ReplicaSet scaled to zero is a rollback target: it must survive.
    {"kind": "ReplicaSet", "spec": {"replicas": 0, "template": {"spec": {"containers": [{"image": f"{REG}/platform@{ROLLBACK}"}]}}}},
]}


def fake_run(calls, rollouts_missing=True):
    def run(*args):
        calls.append(args)
        if args[:2] == ("kubectl", "get") and args[2] == prune.KINDS:
            return json.dumps(WORKLOADS)
        if args[:3] == ("kubectl", "get", "rollouts.argoproj.io"):
            if rollouts_missing:
                raise subprocess.CalledProcessError(1, args, stderr="no such resource")
            return json.dumps({"items": []})
        if args[1:3] == ("crictl", "images"):
            return json.dumps({"images": CACHED})
        if args[1:3] == ("crictl", "rmi"):
            return ""
        raise AssertionError(args)
    return run


def test_only_unreferenced_nexora_images_are_removed(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(prune, "run", fake_run(calls))
    assert prune.main([f"{REG}/validation@{CURRENT}"]) == 0
    removed = [c[3] for c in calls if c[1:3] == ("crictl", "rmi")]
    # STALE platform and the old validation image go; the running release, the rollback target and
    # non-NEXORA images (even with the same digest text) stay.
    assert sorted(removed) == sorted([CACHED[2]["id"], CACHED[3]["id"]])
    summary = json.loads(capsys.readouterr().out)
    assert summary["removed"] == 2 and summary["kept"] == 2 and summary["freed_mb"] == 800


def test_release_being_deployed_is_kept_even_before_any_pod_uses_it(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(prune, "run", fake_run(calls))
    prune.main([f"{REG}/platform@{STALE}"])
    assert CACHED[2]["id"] not in [c[3] for c in calls if c[1:3] == ("crictl", "rmi")]


def test_dry_run_removes_nothing(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(prune, "run", fake_run(calls))
    assert prune.main(["--dry-run"]) == 0
    assert not [c for c in calls if c[1:3] == ("crictl", "rmi")]
    assert json.loads(capsys.readouterr().out)["removed"] == 2


def test_images_referenced_by_rollouts_are_kept(monkeypatch):
    WORKLOADS_BAK = WORKLOADS["items"]
    calls = []
    run = fake_run(calls, rollouts_missing=False)

    def with_rollout(*args):
        if args[:3] == ("kubectl", "get", "rollouts.argoproj.io"):
            return json.dumps({"items": [{"spec": {"template": {"spec": {"containers": [{"image": f"{REG}/validation@{VALID_OLD}"}]}}}}]})
        return run(*args)
    monkeypatch.setattr(prune, "run", with_rollout)
    prune.main([])
    assert CACHED[3]["id"] not in [c[3] for c in calls if c[1:3] == ("crictl", "rmi")]
    assert WORKLOADS["items"] is WORKLOADS_BAK


def test_deploy_prunes_only_after_both_rollouts_verify():
    deploy = (ROOT / "deploy/gcp/deploy_on_vm.sh").read_text()
    prune_at = deploy.index("deploy/gcp/prune_images.py")
    assert deploy.rindex('verify_rollout.py" nexora-frontend') < prune_at
    assert "|| \n" not in deploy and "Image cleanup incomplete" in deploy
