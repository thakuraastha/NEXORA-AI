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
def deployment_doc(name):
    annotations = {'deployment.kubernetes.io/revision': '5'}
    if os.environ.get('AUDIT_VERIFIED'):
        annotations.update({'nexora.ai/verified-revision': '3', 'nexora.ai/verified-image': os.environ['AUDIT_VERIFIED'],
                            'nexora.ai/verified-commit': 'e' * 40})
    fences = Path(os.environ['AUDIT_FENCES'])
    claimed = json.loads(fences.read_text()) if fences.exists() else {}
    annotations.update(claimed.get(name, {}))
    # After the rollout failed (marker written), AUDIT_LATE_GENERATION simulates an operator's newer deployment.
    late = os.environ.get('AUDIT_LATE_GENERATION') if Path(os.environ['AUDIT_STATE']).exists() else None
    if os.environ.get('AUDIT_FOREIGN_FENCE') and Path(os.environ['AUDIT_STATE']).exists():
        annotations.update({'nexora.io/fence': '99', 'nexora.io/fence-holder': 'someone-else'})
    return {'metadata': {'name': name, 'annotations': annotations, 'generation': int(late or 7), 'resourceVersion': '40'},
            'spec': {'selector': {'matchLabels': {'app': name}},
                     'template': {'metadata': {'labels': {'app': 'old'}}, 'spec': {'containers': [{'name': 'api', 'image': os.environ['AUDIT_OLD_IMAGE']}]}}}}
def unescape(segment):
    return segment.replace('~1', '/').replace('~0', '~')
if 'delete' in args and '--raw' in args:
    options = json.loads(piped)['preconditions']
    current = json.loads(lease.read_text()) if lease.exists() else None
    if current is None:
        sys.stderr.write('NotFound\n'); sys.exit(1)
    if options.get('resourceVersion') != current['metadata'].get('resourceVersion') or options.get('uid') != current['metadata'].get('uid'):
        sys.stderr.write('Conflict: precondition failed\n'); sys.exit(1)
    lease.unlink(); sys.exit(0)
if 'patch' in args and 'deployment' in args and '--type=json' in args:
    name = args[args.index('deployment') + 1]
    ops = json.loads(args[args.index('-p') + 1]) if '-p' in args else json.loads(Path(args[args.index('--patch-file') + 1]).read_text())
    doc = deployment_doc(name)
    for op in ops:
        if op['op'] != 'test':
            continue
        *parents, key = [unescape(x) for x in op['path'].split('/')[1:]]
        target = doc
        for part in parents:
            target = target.get(part, {})
        if target.get(key, object()) != op['value']:
            sys.stderr.write('The request is invalid: the server rejected our request due to an error in our request\n'); sys.exit(1)
    if '-p' in args:  # a fence claim: remember the annotations it adds
        fences = Path(os.environ['AUDIT_FENCES'])
        claimed = json.loads(fences.read_text()) if fences.exists() else {}
        for op in ops:
            if op['op'] == 'add' and op['path'].startswith('/metadata/annotations/'):
                claimed.setdefault(name, {})[unescape(op['path'].split('/')[-1])] = op['value']
        fences.write_text(json.dumps(claimed))
    sys.exit(0)
if 'lease' in args or (args[2:3] == ['create'] and '-f' in args and 'Lease' in (body := piped)) or \
        (args[2:3] == ['replace']):
    if args[2:3] == ['create']:
        if lease.exists():
            sys.stderr.write('Error from server (AlreadyExists): leases "nexora-operation-lock" already exists\n'); sys.exit(1)
        data = json.loads(body); data['metadata'].update(resourceVersion='1', uid='uid-new'); lease.write_text(json.dumps(data)); print('lease/x'); sys.exit(0)
    if args[2:3] == ['replace']:
        data = json.loads(piped); current = json.loads(lease.read_text())
        if data['metadata'].get('resourceVersion') != current['metadata']['resourceVersion']:
            sys.stderr.write('Conflict\n'); sys.exit(1)
        data['metadata']['resourceVersion'] = str(int(current['metadata']['resourceVersion']) + 1)
        data['metadata']['uid'] = current['metadata'].get('uid'); lease.write_text(json.dumps(data)); print('lease/x'); sys.exit(0)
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
    print(json.dumps(deployment_doc(args[args.index('deployment') + 1])))
elif 'rollout' in args and 'deployment/ollama' in args and os.environ.get('AUDIT_HANG'):
    import time
    Path(os.environ['AUDIT_HANG']).write_text('hanging')
    time.sleep(30)  # Cloud Build's timeout arrives while the deploy waits here
elif 'rollout' in args and 'deployment/nexora-backend' in args:
    # The candidate backend never becomes ready. Restore checks then succeed.
    marker = Path(os.environ['AUDIT_STATE'])
    if not marker.exists():
        marker.write_text('failed'); sys.exit(1)
'''


def run_deploy(tmp_path, rollback_fails=False, ready="1", lease=None, verified=None, rollout_fails=True, extra=None,
               journal=None, background=False):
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
 */scripts/ci/verify_recovery.py)
  printf 'RECOVER %s\\n' "$2" >> "$AUDIT_VERIFICATIONS"
  exit 0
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
           "NEXORA_RELEASE_JOURNAL": str(tmp_path / 'releases' / 'platform-releases.jsonl'),
           "AUDIT_FENCES": str(tmp_path / 'fences.json'), **(extra or {})}
    if journal is not None:
        (tmp_path / 'releases').mkdir(exist_ok=True)
        (tmp_path / 'releases' / 'platform-releases.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in journal))
    if verified:
        env["AUDIT_VERIFIED"] = verified
    if lease is not None:
        (tmp_path / 'lease.json').write_text(json.dumps(lease))
    command = ['bash', str(ROOT / 'deploy/gcp/deploy_on_vm.sh'), NEW, NEW, 'c' * 40]
    if background:
        return subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                start_new_session=True), log
    result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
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
    patches = restores(actions)
    assert len(patches) == 2
    for patch in patches:
        # Fenced: this run's token and holder, and the generation its own apply produced, then the template.
        assert [op['path'] for op in patch if op['op'] == 'test'] == [
            '/metadata/annotations/nexora.io~1fence', '/metadata/annotations/nexora.io~1fence-holder', '/metadata/generation']
        assert patch[1]['value'].startswith('cloud-platform:' + 'c' * 40) and patch[2]['value'] == 7
        (template,) = [op for op in patch if op['op'] == 'replace']
        assert template['path'] == '/spec/template'
        assert template['value']['spec']['containers'][0]['image'] == OLD
    verifications = [line for line in (tmp_path / 'verified').read_text().splitlines() if line.startswith('VERIFY')]
    assert sum(OLD in line for line in verifications) == 2
    # The restored release passes the phased verifier before the digest/HTTP checks.
    assert [line for line in (tmp_path / 'verified').read_text().splitlines() if line.startswith('RECOVER')] == [
        'RECOVER nexora-backend', 'RECOVER nexora-frontend']
    assert 'PRUNE' not in (tmp_path / 'verified').read_text()  # a failed release never removes images
    assert any('delete' in a and '--raw' in a for a in actions)  # released with uid/resourceVersion preconditions
    assert not (tmp_path / 'lease.json').exists()
    # No verified marker: the fallback to the previous release is said out loud and recorded as such.
    assert "falls back to the previous release (no last-verified marker)" in result.stderr
    (entry,) = _recorded(tmp_path)
    assert entry['result'] == ('failed' if rollback_fails else 'rolled_back') and entry['commit_sha'] == 'c' * 40
    assert [(t['deployment'], t['kind'], t['image']) for t in entry['rollback_target']] == [
        ('nexora-backend', 'previous', OLD), ('nexora-frontend', 'previous', OLD)]
    # Only a verified recovery becomes the new last verified release.
    marks = [line for line in (tmp_path / 'verified').read_text().splitlines() if line.startswith('MARK')]
    assert len(marks) == (0 if rollback_fails else 2)


def restores(actions):
    """The rollback patches (JSON patch files), in order; fence claims (-p) are not rollbacks."""
    return [json.loads(Path(a[a.index('--patch-file') + 1]).read_text()) for a in actions
            if 'patch' in a and 'deployment' in a and '--patch-file' in a]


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
    patches = restores(actions)
    assert len(patches) == 2
    for patch in patches:
        (value,) = [op['value'] for op in patch if op['op'] == 'replace']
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
    assert restores(actions) == []  # nothing rolled back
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


def linux_only():
    if not shutil.which("flock"):
        pytest.skip("Deployment uses Linux flock; this control runs on the Ubuntu CI runner")


def _final(result):
    return json.loads(result.stdout.splitlines()[-1])


def test_rollback_never_overwrites_a_newer_deployment_and_records_superseded(tmp_path):
    linux_only()
    # Someone deploys over the release while it is failing: the Deployments move to generation 8.
    result, actions = run_deploy(tmp_path, extra={"AUDIT_LATE_GENERATION": "8"})
    assert result.returncode != 0 and _final(result)['recovery'] == 'superseded_by_newer_deployment', result.stderr
    assert len(restores(actions)) == 2  # attempted, and refused by the API server's generation test
    log = tmp_path / 'verified'
    lines = log.read_text().splitlines() if log.exists() else []
    assert not [line for line in lines if line.startswith(('RECOVER', 'MARK'))]  # nothing verified or re-marked
    (entry,) = _recorded(tmp_path)
    assert entry['result'] == 'failed' and entry['recovery'] == 'superseded_by_newer_deployment'


def test_rollback_of_a_deployment_another_operation_now_owns_is_fenced_out(tmp_path):
    linux_only()
    result, actions = run_deploy(tmp_path, extra={"AUDIT_FOREIGN_FENCE": "1"})
    assert result.returncode != 0 and _final(result)['recovery'] == 'fenced_out', result.stderr
    (entry,) = _recorded(tmp_path)
    assert entry['recovery'] == 'fenced_out' and entry['result'] == 'failed'


def test_fence_tokens_are_claimed_before_the_release_write(tmp_path):
    linux_only()
    result, actions = run_deploy(tmp_path, rollout_fails=False)
    assert result.returncode == 0, result.stderr
    claims = [a for a in actions if 'patch' in a and 'deployment' in a and '-p' in a]
    assert [a[a.index('deployment') + 1] for a in claims] == ['nexora-backend', 'nexora-frontend']
    first_apply = next(i for i, a in enumerate(actions) if 'apply' in a and '-' in a and 'kubernetes/namespace.yaml' not in str(a))
    assert actions.index(claims[-1]) < first_apply
    fences = json.loads((tmp_path / 'fences.json').read_text())
    assert fences['nexora-backend']['nexora.io/fence'] == '1'
    assert fences['nexora-backend']['nexora.io/fence-holder'].startswith('cloud-platform:' + 'c' * 40)
    journal = [json.loads(line) for line in (tmp_path / 'releases/platform-releases.jsonl').read_text().splitlines()]
    assert [e.get('phase') for e in journal] == ['started', None] and journal[0]['finished'] is True


def test_a_sigkilled_deploy_is_recorded_interrupted_by_the_next_one_which_continues(tmp_path):
    linux_only()
    dead = "cloud-platform:" + "d" * 40 + ":1-1"
    started = {"phase": "started", "commit_sha": "d" * 40, "image": OLD, "started_at": "2026-12-15T10:00:00Z",
               "holder": dead, "finished": False}
    # The killed run's Lease is still live (it would block for 55 minutes); its holder is provably dead.
    result, actions = run_deploy(tmp_path, journal=[started], lease=_lease(dead, 60, 3300), rollout_fails=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert '"took_over_dead": "cloud-platform:' in result.stdout
    interrupted, success = _recorded(tmp_path)
    assert interrupted['result'] == 'interrupted' and interrupted['recovery'] == 'interrupted'
    assert interrupted['commit_sha'] == 'd' * 40 and interrupted['exit_code'] is None
    assert [(o['deployment'], o['image']) for o in interrupted['observed']] == [
        ('nexora-backend', OLD), ('nexora-frontend', OLD)]
    assert success['result'] == 'success'
    journal = [json.loads(line) for line in (tmp_path / 'releases/platform-releases.jsonl').read_text().splitlines()]
    assert all(e['finished'] for e in journal if e.get('phase') == 'started')
    # The interrupted run is reported, never redeployed: no rollback patch was made for it.
    assert restores(actions) == []


def test_term_during_the_deploy_rolls_back_fenced_and_records_the_outcome(tmp_path):
    linux_only()
    import signal
    import time

    hang = tmp_path / 'hanging'
    process, log = run_deploy(tmp_path, extra={"AUDIT_HANG": str(hang)}, background=True)
    deadline = time.monotonic() + 30
    while not hang.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert hang.exists(), process.stderr.read() if process.poll() is not None else 'deploy never reached the rollout'
    os.killpg(process.pid, signal.SIGTERM)  # like Cloud Build's timeout: the deploy and its running command
    stdout, stderr = process.communicate(timeout=60)
    assert process.returncode == 143, stdout + stderr
    assert json.loads(stdout.splitlines()[-1])['recovery'] == 'verified'
    actions = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(restores(actions)) == 2
    (entry,) = _recorded(tmp_path)
    assert entry['result'] == 'rolled_back' and entry['exit_code'] == 143
    journal = [json.loads(line) for line in (tmp_path / 'releases/platform-releases.jsonl').read_text().splitlines()]
    assert [e['finished'] for e in journal if e.get('phase') == 'started'] == [True]
    assert not (tmp_path / 'lease.json').exists()
