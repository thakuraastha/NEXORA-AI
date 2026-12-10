"""Exercise the actual deployment shell's failure path with disposable command doubles."""
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
OLD = "example.com/nexora/platform@sha256:" + "a" * 64
NEW = "example.com/nexora/platform@sha256:" + "b" * 64


KUBECTL_DOUBLE = r'''import sys, os, json
from pathlib import Path
args = sys.argv[1:]
with open(os.environ['AUDIT_ACTION_LOG'], 'a') as stream:
    stream.write(json.dumps(args) + '\n')
lease = Path(os.environ['AUDIT_LEASE'])
# Like the real kubectl, always consume piped input (-f - or --patch-file /dev/stdin); exiting
# without reading races the writer into a broken pipe, and pipefail then aborts the script.
piped = ''
if ('-f' in args and args[args.index('-f') + 1] == '-') or (
        '--patch-file' in args and args[args.index('--patch-file') + 1] == '/dev/stdin'):
    piped = sys.stdin.read()
if 'lease' in args or (args[2:3] == ['create'] and '-f' in args and 'Lease' in (body := piped)) or \
        (args[2:3] == ['replace']):
    if args[2:3] == ['create']:
        if lease.exists():
            sys.stderr.write('Error from server (AlreadyExists): leases "nexora-operation-lock" already exists\n'); sys.exit(1)
        data = json.loads(body); data['metadata']['resourceVersion'] = '1'; lease.write_text(json.dumps(data)); print('lease/x'); sys.exit(0)
    if args[2:3] == ['replace']:
        data = json.loads(piped); current = json.loads(lease.read_text())
        if data['metadata'].get('resourceVersion') != current['metadata']['resourceVersion']:
            sys.stderr.write('Conflict\n'); sys.exit(1)
        data['metadata']['resourceVersion'] = str(int(current['metadata']['resourceVersion']) + 1); lease.write_text(json.dumps(data)); print('lease/x'); sys.exit(0)
    if 'get' in args:
        if not lease.exists():
            sys.stderr.write('NotFound\n'); sys.exit(1)
        print(lease.read_text()); sys.exit(0)
    if 'delete' in args:
        lease.unlink(missing_ok=True); sys.exit(0)
if 'jsonpath={.status.readyReplicas}' in args:
    print(os.environ.get('AUDIT_READY', '1'))
elif 'exec' in args and '-i' in args:
    # The release recorder: entries on stdin, posted from inside the backend pod.
    entries = json.loads(sys.stdin.read())
    with open(os.environ['AUDIT_RECORDS'], 'a') as stream:
        stream.write(json.dumps(entries) + '\n')
    print(json.dumps([201] * len(entries)))
elif 'exec' in args:
    print('0')
elif 'get' in args and 'replicasets' in args:
    # With AUDIT_VERIFIED set, Kubernetes still keeps the ReplicaSet of the last verified release (revision 3).
    verified = os.environ.get('AUDIT_VERIFIED')
    name = 'nexora-frontend' if 'app=nexora-frontend' in args else 'nexora-backend'
    items = [{'metadata': {'annotations': {'deployment.kubernetes.io/revision': '3'},
                           'ownerReferences': [{'kind': 'Deployment', 'name': name}]},
              'spec': {'template': {'metadata': {'labels': {'app': 'old', 'pod-template-hash': 'h3'}},
                                    'spec': {'containers': [{'name': 'api', 'image': verified}]}}}}] if verified else []
    print(json.dumps({'items': items}))
elif 'get' in args and 'deployment' in args and '-o' in args:
    name = args[args.index('deployment') + 1]
    annotations = {'deployment.kubernetes.io/revision': '5'}
    if os.environ.get('AUDIT_VERIFIED'):
        annotations.update({'nexora.ai/verified-revision': '3', 'nexora.ai/verified-image': os.environ['AUDIT_VERIFIED'],
                            'nexora.ai/verified-commit': 'e' * 40})
    print(json.dumps({'metadata': {'name': name, 'annotations': annotations},
                      'spec': {'selector': {'matchLabels': {'app': name}},
                               'template': {'metadata': {'labels': {'app': 'old'}}, 'spec': {'containers': [{'name': 'api', 'image': os.environ['AUDIT_OLD_IMAGE']}]}}}}))
elif 'rollout' in args and 'deployment/nexora-backend' in args:
    # The candidate backend never becomes ready. Restore checks then succeed.
    marker = Path(os.environ['AUDIT_STATE'])
    if not marker.exists():
        marker.write_text('failed'); sys.exit(1)
'''


def run_deploy(tmp_path, rollback_fails=False, ready="1", lease=None, verified=None, rollout_fails=True):
    """Run the real deploy script against command doubles; returns (result, actions)."""
    if not rollout_fails:
        (tmp_path / 'state').write_text('already failed once: the rollout double now succeeds')
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "actions.jsonl"
    def executable(name, source):
        path = bindir / name
        path.write_text(source)
        path.chmod(0o755)
    executable("kubectl", "#!" + sys.executable + '\n' + KUBECTL_DOUBLE)
    executable("curl", '#!/bin/sh\ncase "$*" in *project/project-id*) echo audit-project;; *nexora-domain*) echo audit.invalid;;'
               ' *secretmanager.googleapis.com*) echo \'{"payload":{"data":"YXVkaXQtcmVwby10b2tlbg=="}}\';;'
               ' *) echo \'{"access_token":"audit-fixture"}\';; esac\n')
    for name in ['install', 'apparmor_parser', 'helm', 'k3s', 'systemctl']:
        executable(name, '#!/bin/sh\nexit 0\n')
    executable("python3", '''#!/bin/sh
case "$1" in
 */scripts/ci/verify_rollout.py)
  printf 'VERIFY %s %s\\n' "$2" "$3" >> "$AUDIT_VERIFICATIONS"
  [ "$AUDIT_ROLLBACK_FAILS" != 1 ]
  exit $?
  ;;
 */deploy/gcp/prune_images.py)
  printf 'PRUNE %s\\n' "$2" >> "$AUDIT_VERIFICATIONS"
  exit 0
  ;;
 */scripts/ci/platform_release.py)
  if [ "$2" = mark-verified ]; then
    printf 'MARK %s %s %s %s\\n' "$3" "$4" "$5" "$6" >> "$AUDIT_VERIFICATIONS"
    exit 0
  fi
  ;;
esac
exec "$AUDIT_PYTHON" "$@"
''')
    env = {**os.environ, "PATH": str(bindir) + os.pathsep + os.environ['PATH'],
           "NEXORA_DEPLOY_LOCK_FILE": str(tmp_path / 'lock'), "AUDIT_ACTION_LOG": str(log),
           "AUDIT_STATE": str(tmp_path / 'state'), "AUDIT_OLD_IMAGE": OLD, "AUDIT_PYTHON": sys.executable,
           "AUDIT_VERIFICATIONS": str(tmp_path / 'verified'), "AUDIT_ROLLBACK_FAILS": '1' if rollback_fails else '0',
           "AUDIT_LEASE": str(tmp_path / 'lease.json'), "AUDIT_READY": ready,
           "NEXORA_JOURNALD_DIR": str(tmp_path / 'journald'), "AUDIT_RECORDS": str(tmp_path / 'records.jsonl'),
           "NEXORA_RELEASE_JOURNAL": str(tmp_path / 'releases' / 'platform-releases.jsonl')}
    if verified:
        env["AUDIT_VERIFIED"] = verified
    if lease is not None:
        (tmp_path / 'lease.json').write_text(json.dumps(lease))
    result = subprocess.run(['bash', str(ROOT / 'deploy/gcp/deploy_on_vm.sh'), NEW, NEW, 'c' * 40],
                            env=env, capture_output=True, text=True, timeout=60)
    actions = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return result, actions


@pytest.mark.parametrize("rollback_fails", [False, True])
def test_failed_rollout_restores_templates_and_never_reports_success(tmp_path, rollback_fails):
    if not shutil.which("flock"):
        pytest.skip("Deployment uses Linux flock; this control runs on the Ubuntu CI runner")
    result, actions = run_deploy(tmp_path, rollback_fails)
    assert result.returncode != 0, result.stdout + result.stderr
    expected = 'rollback_failed' if rollback_fails else 'verified'
    assert json.loads(result.stdout.splitlines()[-1])['recovery'] == expected
    assert json.loads(result.stdout.splitlines()[-1])['exit_code'] != 0
    patches = [a for a in actions if 'patch' in a and 'deployment' in a]
    assert len(patches) == 2
    for args in patches:
        path = args[args.index('--patch-file') + 1]
        patch = json.loads(Path(path).read_text())
        assert patch[0]['path'] == '/spec/template'
        assert patch[0]['value']['spec']['containers'][0]['image'] == OLD
    verifications = [line for line in (tmp_path / 'verified').read_text().splitlines() if line.startswith('VERIFY')]
    assert sum(OLD in line for line in verifications) == 2
    assert 'PRUNE' not in (tmp_path / 'verified').read_text()  # a failed release never removes images
    assert any('delete' in a and 'lease' in a for a in actions)
    # No verified marker: the fallback to the previous release is said out loud and recorded as such.
    assert "falls back to the previous release (no last-verified marker)" in result.stderr
    (entry,) = _recorded(tmp_path)
    assert entry['result'] == ('failed' if rollback_fails else 'rolled_back') and entry['commit_sha'] == 'c' * 40
    assert [(t['deployment'], t['kind'], t['image']) for t in entry['rollback_target']] == [
        ('nexora-backend', 'previous', OLD), ('nexora-frontend', 'previous', OLD)]
    # Only a verified recovery becomes the new last verified release.
    marks = [line for line in (tmp_path / 'verified').read_text().splitlines() if line.startswith('MARK')]
    assert len(marks) == (0 if rollback_fails else 2)


VERIFIED = "example.com/nexora/platform@sha256:" + "e" * 64
# The fixture token and its base64 form, which a Kubernetes Secret would carry.
SECRETS = ("audit-fixture", "audit-repo-token", base64.b64encode(b"audit-repo-token").decode())


def _recorded(tmp_path):
    """Release entries the deploy sent to the backend (through the backend pod), in order."""
    path = tmp_path / 'records.jsonl'
    return [entry for line in path.read_text().splitlines() for entry in json.loads(line)] if path.exists() else []


def test_failed_rollout_restores_the_last_verified_release_not_the_previous_one(tmp_path):
    if not shutil.which("flock"):
        pytest.skip("Deployment uses Linux flock; this control runs on the Ubuntu CI runner")
    result, actions = run_deploy(tmp_path, verified=VERIFIED)
    assert result.returncode != 0, result.stdout + result.stderr
    assert json.loads(result.stdout.splitlines()[-1])['recovery'] == 'verified'
    patches = [a for a in actions if 'patch' in a and 'deployment' in a]
    assert len(patches) == 2
    for args in patches:
        value = json.loads(Path(args[args.index('--patch-file') + 1]).read_text())[0]['value']
        assert value['spec']['containers'][0]['image'] == VERIFIED  # not OLD, the template running before
        assert value['metadata']['labels'] == {'app': 'old'}  # the ReplicaSet's pod-template-hash is not copied
    lines = (tmp_path / 'verified').read_text().splitlines()
    assert [line.split()[2] for line in lines if line.startswith('VERIFY')] == [VERIFIED, VERIFIED]
    # The restored release is re-marked (a rollback renumbers its revision), keeping its own commit.
    assert [line.split()[1:] for line in lines if line.startswith('MARK')] == [
        ['nexora-backend', 'api', VERIFIED, 'e' * 40], ['nexora-frontend', 'ui', VERIFIED, 'e' * 40]]
    assert "automatic rollback target is the last verified revision 3" in result.stdout
    (entry,) = _recorded(tmp_path)
    assert entry['result'] == 'rolled_back' and entry['recovery'] == 'verified' and entry['image'] == NEW
    assert entry['started_at'] <= entry['finished_at']
    assert [(t['kind'], t['revision'], t['commit_sha']) for t in entry['rollback_target']] == [('verified', '3', 'e' * 40)] * 2
    journal = [json.loads(line) for line in (tmp_path / 'releases/platform-releases.jsonl').read_text().splitlines()]
    assert journal[-1]['recorded'] is True and journal[-1]['commit_sha'] == 'c' * 40
    for secret in SECRETS:
        assert secret not in result.stdout + result.stderr
        assert secret not in (tmp_path / 'records.jsonl').read_text()


def test_verified_release_becomes_the_rollback_target_and_is_recorded(tmp_path):
    if not shutil.which("flock"):
        pytest.skip("Deployment uses Linux flock; this control runs on the Ubuntu CI runner")
    result, actions = run_deploy(tmp_path, rollout_fails=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not [a for a in actions if 'patch' in a and 'deployment' in a]  # nothing rolled back
    lines = (tmp_path / 'verified').read_text().splitlines()
    kinds = [line.split()[0] for line in lines]
    # Marked only after both post-deploy verifications passed, and before images are pruned.
    assert kinds == ['VERIFY', 'VERIFY', 'MARK', 'MARK', 'PRUNE']
    assert [line.split()[1:] for line in lines if line.startswith('MARK')] == [
        ['nexora-backend', 'api', NEW, 'c' * 40], ['nexora-frontend', 'ui', NEW, 'c' * 40]]
    (entry,) = _recorded(tmp_path)
    assert entry['result'] == 'success' and entry['exit_code'] == 0 and entry['rollback_target'] == []
    assert entry['image'] == NEW and entry['recovery'] == 'not_required'
    assert json.loads(result.stdout.splitlines()[-1])['exit_code'] == 0


def _lease(holder, seconds_ago, duration):
    from datetime import datetime, timedelta, timezone

    stamp = (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return {"apiVersion": "coordination.k8s.io/v1", "kind": "Lease",
            "metadata": {"name": "nexora-operation-lock", "resourceVersion": "7"},
            "spec": {"holderIdentity": holder, "leaseDurationSeconds": duration, "renewTime": stamp}}


def test_live_lease_refuses_before_any_cluster_change(tmp_path):
    if not shutil.which("flock"):
        pytest.skip("Deployment uses Linux flock; this control runs on the Ubuntu CI runner")
    held = _lease("controller:release-app", 30, 600)
    result, actions = run_deploy(tmp_path, lease=held)
    assert result.returncode == 75, result.stdout + result.stderr
    assert '"lease": "busy"' in result.stdout and "controller:release-app" in result.stdout
    # Only the idempotent namespace apply precedes the lock (the namespace may not exist yet).
    assert not [a for a in actions if {"patch", "exec", "delete", "replace"} & set(a)]
    assert [a for a in actions if "apply" in a] == [["apply", "-f", str(ROOT / "kubernetes/namespace.yaml")]]
    assert json.loads((tmp_path / "lease.json").read_text())["spec"]["holderIdentity"] == "controller:release-app"


def test_expired_lease_from_killed_run_is_taken_over_and_released(tmp_path):
    if not shutil.which("flock"):
        pytest.skip("Deployment uses Linux flock; this control runs on the Ubuntu CI runner")
    stale = _lease("cloud-platform:" + "d" * 40 + ":1-1", 4000, 3300)
    result, actions = run_deploy(tmp_path, lease=stale)
    # The run proceeds past the lock (the rollout double then fails and rolls back).
    assert '"took_over_expired": "cloud-platform:' in result.stdout, result.stdout + result.stderr
    assert any("replace" in a for a in actions)
    assert any("patch" in a for a in actions)
    assert not (tmp_path / "lease.json").exists()


def test_unready_backend_does_not_block_the_repairing_deployment(tmp_path):
    if not shutil.which("flock"):
        pytest.skip("Deployment uses Linux flock; this control runs on the Ubuntu CI runner")
    result, actions = run_deploy(tmp_path, ready="")
    assert "Backend has no ready pod" in result.stdout, result.stdout + result.stderr
    # No generation-job check runs against the unready backend. (The release recorder's best-effort exec at the
    # end, entries on stdin with -i, is a separate step and never blocks or fails the deploy.)
    assert not [a for a in actions if "exec" in a and "deploy/nexora-backend" in a and "-i" not in a]
    assert any("apply" in a for a in actions)


def test_linux_lock_rejects_overlapping_platform_mutation(tmp_path):
    if not shutil.which('flock'):
        pytest.skip('Linux flock control executes on Ubuntu CI')
    lock = tmp_path / 'lock'
    ready = tmp_path / 'ready'
    holder = subprocess.Popen(['flock', str(lock), 'sh', '-c', 'touch "$1"; sleep 5', 'audit', str(ready)])
    try:
        import time
        deadline = time.monotonic() + 3
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert ready.exists()
        contender = subprocess.run(['flock', '-n', str(lock), 'sh', '-c', 'exit 0'], timeout=3)
        assert contender.returncode == 1
    finally:
        holder.wait(timeout=8)
