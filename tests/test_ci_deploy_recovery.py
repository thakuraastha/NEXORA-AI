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


@pytest.mark.parametrize("rollback_fails", [False, True])
def test_failed_rollout_restores_templates_and_never_reports_success(tmp_path, rollback_fails):
    if not shutil.which("flock"):
        pytest.skip("Deployment uses Linux flock; this control runs on the Ubuntu CI runner")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "actions.jsonl"
    def executable(name, source):
        path = bindir / name
        path.write_text(source)
        path.chmod(0o755)
    executable("kubectl", "#!" + sys.executable + '\n' + '''import sys,os,json
from pathlib import Path
args=sys.argv[1:]
with open(os.environ['AUDIT_ACTION_LOG'],'a') as stream: stream.write(json.dumps(args)+'\\n')
if 'create' in args and '-o' in args:
 print('lease-test')
elif 'lease' in args and 'get' in args:
 print('lease-test')
elif 'exec' in args:
 print('0')
elif 'get' in args and 'deployment' in args and '-o' in args:
 print(json.dumps({'spec':{'template':{'metadata':{'labels':{'app':'old'}},'spec':{'containers':[{'name':'api','image':os.environ['AUDIT_OLD_IMAGE']}]}}}}))
elif 'rollout' in args and 'deployment/nexora-backend' in args:
 # The candidate backend never becomes ready. Restore checks then succeed.
 marker=Path(os.environ['AUDIT_STATE'])
 if not marker.exists(): marker.write_text('failed');sys.exit(1)
''')
    executable("curl", '#!/bin/sh\ncase "$*" in *project/project-id*) echo audit-project;; *nexora-domain*) echo audit.invalid;; *) echo \'{"access_token":"audit-fixture"}\';; esac\n')
    for name in ['install', 'apparmor_parser', 'helm', 'k3s']:
        executable(name, '#!/bin/sh\nexit 0\n')
    executable("python3", '''#!/bin/sh
case "$1" in
 */scripts/ci/verify_rollout.py)
  printf 'VERIFY %s %s\\n' "$2" "$3" >> "$AUDIT_VERIFICATIONS"
  [ "$AUDIT_ROLLBACK_FAILS" != 1 ]
  exit $?
  ;;
esac
exec "$AUDIT_PYTHON" "$@"
''')
    env = {**os.environ, "PATH": str(bindir) + os.pathsep + os.environ['PATH'],
           "NEXORA_DEPLOY_LOCK_FILE": str(tmp_path / 'lock'), "AUDIT_ACTION_LOG": str(log),
           "AUDIT_STATE": str(tmp_path / 'state'), "AUDIT_OLD_IMAGE": OLD, "AUDIT_PYTHON": sys.executable,
           "AUDIT_VERIFICATIONS": str(tmp_path / 'verified'), "AUDIT_ROLLBACK_FAILS": '1' if rollback_fails else '0'}
    result = subprocess.run(['bash', str(ROOT / 'deploy/gcp/deploy_on_vm.sh'), NEW, NEW, 'c' * 40],
                            env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode != 0, result.stdout + result.stderr
    expected = 'rollback_failed' if rollback_fails else 'verified'
    assert json.loads(result.stdout.splitlines()[-1])['recovery'] == expected
    assert json.loads(result.stdout.splitlines()[-1])['exit_code'] != 0
    actions = [json.loads(line) for line in log.read_text().splitlines()]
    patches = [a for a in actions if 'patch' in a and 'deployment' in a]
    assert len(patches) == 2
    for args in patches:
        path = args[args.index('--patch-file') + 1]
        patch = json.loads(Path(path).read_text())
        assert patch[0]['path'] == '/spec/template'
        assert patch[0]['value']['spec']['containers'][0]['image'] == OLD
    assert (tmp_path / 'verified').read_text().count(OLD) == 2
    assert any('delete' in a and 'lease' in a for a in actions)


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
