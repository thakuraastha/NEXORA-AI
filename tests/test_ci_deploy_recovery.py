"""Exercise the actual deployment shell's failure path with disposable command doubles."""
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
elif 'exec' in args:
    print('0')
elif 'get' in args and 'deployment' in args and '-o' in args:
    print(json.dumps({'spec': {'template': {'metadata': {'labels': {'app': 'old'}}, 'spec': {'containers': [{'name': 'api', 'image': os.environ['AUDIT_OLD_IMAGE']}]}}}}))
elif 'rollout' in args and 'deployment/nexora-backend' in args:
    # The candidate backend never becomes ready. Restore checks then succeed.
    marker = Path(os.environ['AUDIT_STATE'])
    if not marker.exists():
        marker.write_text('failed'); sys.exit(1)
'''


def run_deploy(tmp_path, rollback_fails=False, ready="1", lease=None):
    """Run the real deploy script against command doubles; returns (result, actions)."""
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
esac
exec "$AUDIT_PYTHON" "$@"
''')
    env = {**os.environ, "PATH": str(bindir) + os.pathsep + os.environ['PATH'],
           "NEXORA_DEPLOY_LOCK_FILE": str(tmp_path / 'lock'), "AUDIT_ACTION_LOG": str(log),
           "AUDIT_STATE": str(tmp_path / 'state'), "AUDIT_OLD_IMAGE": OLD, "AUDIT_PYTHON": sys.executable,
           "AUDIT_VERIFICATIONS": str(tmp_path / 'verified'), "AUDIT_ROLLBACK_FAILS": '1' if rollback_fails else '0',
           "AUDIT_LEASE": str(tmp_path / 'lease.json'), "AUDIT_READY": ready,
           "NEXORA_JOURNALD_DIR": str(tmp_path / 'journald')}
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
    assert (tmp_path / 'verified').read_text().count(OLD) == 2
    assert 'PRUNE' not in (tmp_path / 'verified').read_text()  # a failed release never removes images
    assert any('delete' in a and 'lease' in a for a in actions)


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
    assert not [a for a in actions if "exec" in a and "deploy/nexora-backend" in a]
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
