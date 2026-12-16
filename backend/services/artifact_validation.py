"""Run approved artifacts in restricted Kubernetes Jobs; no host execution fallback."""

import base64
import gzip
import json
import os
import re
import time
import uuid
from backend.core.config import settings
from backend.core.security import safe_path, content_hash, redact

HARNESS = r"""
import hashlib, json, os, re, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path
from html.parser import HTMLParser
ACCEPTANCE = Path('/opt/nexora-acceptance')
BASE = 'http://127.0.0.1:8080'
spec_id = os.environ.get('NEXORA_ACCEPTANCE_SPEC', '')
deadline = time.monotonic() + int(os.environ.get('NEXORA_ACCEPTANCE_DEADLINE', '100')) - 8
stages = {name: {'status': 'not_run'} for name in ['static', 'runtime', 'browser']}
stages['browser'] = {'status': 'skipped', 'reason': 'No acceptance spec selected'}
servers = []


def remaining(cap):
    return max(5, min(cap, deadline - time.monotonic()))


def bundle(root, spec):
    # Same digest as scripts/run_generation_benchmark.py: the operator can prove which tests ran.
    digest = hashlib.sha256()
    for name in ['pytest.ini', 'conftest.py', 'support.py', 'specs/' + spec + '.json', 'test_' + spec.replace('-', '_') + '.py']:
        digest.update(name.encode() + b'\0' + (root / name).read_bytes() + b'\0')
    return digest.hexdigest()


def start():
    server = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8080'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    servers.append(server)
    # Up to 20 s (within the Job's budget): a loaded node can need more than a few seconds to import the app.
    ready_by = time.monotonic() + remaining(20)
    while time.monotonic() < ready_by:
        try:
            with urllib.request.urlopen(BASE + '/health', timeout=1) as response:
                assert response.status == 200
                assert json.load(response).get('status') == 'ok'
            with urllib.request.urlopen(BASE + '/openapi.json', timeout=2) as response:
                assert json.load(response)['paths']
            return server
        except Exception:
            if server.poll() is not None: raise RuntimeError('Application process exited')
            time.sleep(.1)
    raise RuntimeError('Application startup timed out')


def stop(server):
    try:
        server.terminate()
        server.wait(timeout=3)
    except (PermissionError, ProcessLookupError, subprocess.TimeoutExpired) as exc:
        print('NEXORA_CLEANUP_NOTE: ' + type(exc).__name__, flush=True)


def fail(stage, reason):
    stages[stage] = {'status': 'failed', 'reason': str(reason)[-800:]}
    print('NEXORA_STAGE_FAILED ' + stage + ': ' + str(reason)[-800:], flush=True)
    sys.exit(1)


def acceptance(marker, cap):
    # Fresh process per stage: every acceptance file starts against an empty application.
    test = ACCEPTANCE / ('test_' + spec_id.replace('-', '_') + '.py')
    env = {key: value for key, value in os.environ.items() if key != 'PYTHONPATH'}
    env.update(HOME='/tmp', TMPDIR='/tmp', NEXORA_BASE_URL=BASE, NEXORA_ACCEPTANCE_SPEC_FILE=str(ACCEPTANCE / 'specs' / (spec_id + '.json')))
    server = start()
    try:
        run = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', '-c', str(ACCEPTANCE / 'pytest.ini'), '--rootdir', str(ACCEPTANCE), '-m', marker, str(test)], cwd=str(ACCEPTANCE), env=env, capture_output=True, text=True, timeout=remaining(cap))
    finally:
        stop(server)
    tail = (run.stdout[-1500:] + run.stderr[-500:]).strip()
    print('NEXORA_ACCEPTANCE_OUTPUT ' + marker + '\n' + tail, flush=True)
    failures = [line[:200] for line in run.stdout.splitlines() if line.startswith(('FAILED ', 'ERROR '))][:4]
    return run.returncode, '; '.join(failures + [(tail.splitlines() or [''])[-1][-200:]])


try:
    spec = None
    if spec_id:
        spec_file = ACCEPTANCE / 'specs' / (spec_id + '.json')
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]{2,63}', spec_id) or not spec_file.is_file():
            fail('runtime', 'Unknown acceptance spec: ' + spec_id)
        spec = json.loads(spec_file.read_text())
        stages['acceptance_bundle'] = {'spec': spec_id, 'sha256': bundle(ACCEPTANCE, spec_id)}
        stages['browser'] = {'status': 'not_run'} if spec['profile'] == 'fastapi-web' else {'status': 'skipped', 'reason': 'API-only profile'}
    try:
        for source in sorted(Path('web').rglob('*.js')) if Path('web').is_dir() else []:
            checked = subprocess.run(['node', '--check', '--input-type=module'], input=source.read_text(), capture_output=True, text=True, timeout=8)
            if checked.returncode:
                raise AssertionError('Browser JavaScript syntax failed: ' + str(source) + '\n' + checked.stderr[-2000:])
        tests = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider'], capture_output=True, text=True, timeout=remaining(50))
        print(tests.stdout[-10000:] + tests.stderr[-2000:], flush=True)
        if tests.returncode:
            raise AssertionError('Generated tests failed: ' + (tests.stdout.strip().splitlines() or [''])[-1][-300:])
        stages['static'] = {'status': 'passed', 'checks': ['javascript_syntax', 'generated_tests']}
    except Exception as exc:
        fail('static', exc)
    try:
        server = start()
        print('NEXORA_SMOKE_PASSED', flush=True)
        if Path('web/index.html').is_file():
            with urllib.request.urlopen(BASE + '/', timeout=3) as response:
                assert response.status == 200 and 'text/html' in response.headers.get('Content-Type', '')
                page = response.read().decode()
            class Assets(HTMLParser):
                def handle_starttag(self, tag, attrs):
                    values = dict(attrs)
                    if tag in {'script', 'link', 'img', 'source'}:
                        reference = values.get('src') or values.get('href')
                        if reference:
                            assert reference.startswith('/assets/') and '..' not in reference and not reference.startswith('//'), 'External or escaped browser asset'
                            with urllib.request.urlopen(BASE + reference, timeout=3) as response:
                                assert response.status == 200 and response.read(), 'Missing browser asset'
            Assets().feed(page)
            print('NEXORA_WEB_ASSETS_PASSED', flush=True)
        cases = json.loads(sys.argv[1])
        for case in cases:
            payload = json.dumps(case['request_json']).encode() if case.get('request_json') is not None else None
            request = urllib.request.Request(BASE + case['path'], data=payload, method=case['method'], headers={'Content-Type': 'application/json'})
            try:
                response = urllib.request.urlopen(request, timeout=3)
            except urllib.error.HTTPError as error:
                response = error
            with response:
                assert response.status == case['status'], 'Approved response status mismatch: ' + case['path']
                if case.get('expected_json') is not None:
                    actual = json.load(response)
                    assert isinstance(actual, dict) and all(actual.get(k) == v for k, v in case['expected_json'].items()), 'Approved response JSON mismatch: ' + case['path']
        print('NEXORA_APPROVED_EXAMPLES_PASSED: ' + str(len(cases)), flush=True)
        stop(server)
        checks = ['startup', 'health', 'openapi', 'approved_examples'] + (['browser_assets'] if Path('web/index.html').is_file() else [])
        if spec:
            code, summary = acceptance('not browser', 60)
            assert code == 0, 'API acceptance tests failed: ' + summary
            checks.append('api_acceptance')
        stages['runtime'] = {'status': 'passed', 'checks': checks}
    except Exception as exc:
        fail('runtime', exc)
    if spec and spec['profile'] == 'fastapi-web':
        try:
            code, summary = acceptance('browser', 150)
            assert code == 0, 'Browser acceptance tests failed: ' + summary
            stages['browser'] = {'status': 'passed', 'checks': ['ui_actions_call_api', 'narrow_viewport']}
        except Exception as exc:
            fail('browser', exc)
finally:
    # Cleanup must not turn passed checks into a failure: some restricted runtimes refuse
    # SIGTERM to the child (EPERM), and the Job's container is torn down regardless.
    try:
        for server in servers:
            if server.poll() is None:
                server.terminate()
                server.wait(timeout=3)
    except (PermissionError, ProcessLookupError, subprocess.TimeoutExpired) as exc:
        print('NEXORA_CLEANUP_NOTE: ' + type(exc).__name__, flush=True)
    print('NEXORA_STAGES ' + json.dumps(stages, sort_keys=True), flush=True)
"""


INIT = r"""
import base64, gzip, json
from pathlib import Path, PurePosixPath
files = json.loads(gzip.decompress(Path('/input/source.gz').read_bytes()))
for name, source in files.items():
    p = PurePosixPath(name)
    assert not p.is_absolute() and '..' not in p.parts and str(p) == name
    target = Path('/workspace') / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source)
"""


def validation_client():
    from kubernetes import client, config

    if os.getenv("KUBERNETES_SERVICE_HOST"):
        config.load_incluster_config()
        api = client.ApiClient()
    elif settings().validation_kubeconfig:
        api = config.new_client_from_config(config_file=settings().validation_kubeconfig)
    else:
        raise ValueError("Kubernetes validation credentials are not configured")
    return client.CoreV1Api(api), client.BatchV1Api(api)


ACCEPTANCE_SPEC = re.compile(r"[a-z0-9][a-z0-9-]{2,63}")
ACCEPTANCE_DEADLINE = (100, 600)


def acceptance_options(spec_id, timeout_seconds):
    """Bound a benchmark acceptance run: the spec's tests are fixed in the validation image, selected by id only."""
    if not isinstance(spec_id, str) or not ACCEPTANCE_SPEC.fullmatch(spec_id):
        raise ValueError("Acceptance spec id must be 3-64 lowercase letters, digits or hyphens")
    low, high = ACCEPTANCE_DEADLINE
    return {"spec_id": spec_id, "deadline_seconds": min(max(int(timeout_seconds), low), high)}


def parse_stages(output):
    """The harness prints its stage summary last; a generated test cannot pre-empt it by printing an earlier line."""
    for line in reversed(output.splitlines()):
        if line.startswith("NEXORA_STAGES "):
            try:
                stages = json.loads(line.removeprefix("NEXORA_STAGES "))
            except ValueError:
                return None
            return stages if isinstance(stages, dict) else None
    return None


def stage_verdict(stages, acceptance):
    """True only when every stage the run requires passed; a web spec needs its browser stage."""
    if not isinstance(stages, dict):
        return False
    required = ["static", "runtime"] + (["browser"] if acceptance and stages.get("browser", {}).get("status") != "skipped" else [])
    if acceptance and stages.get("acceptance_bundle", {}).get("spec") != acceptance["spec_id"]:
        return False
    return all(stages.get(name, {}).get("status") == "passed" for name in required)


def job_spec(name, image, examples, version, acceptance=None):
    security = {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}}
    # A headless browser needs more memory and scratch space than the HTTP checks; both stay bounded.
    memory, scratch = ("1Gi", "256Mi") if acceptance else ("512Mi", "64Mi")
    base = {
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "securityContext": security,
        "resources": {"requests": {"cpu": "100m", "memory": "128Mi"}, "limits": {"cpu": "1", "memory": memory}},
    }
    env = [
        {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
        {"name": "PYTHONPATH", "value": "/workspace"},
    ]
    if acceptance:
        env += [
            {"name": "NEXORA_ACCEPTANCE_SPEC", "value": acceptance["spec_id"]},
            {"name": "NEXORA_ACCEPTANCE_DEADLINE", "value": str(acceptance["deadline_seconds"])},
            {"name": "HOME", "value": "/tmp"},
        ]
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "labels": {"app": "nexora-validation", "source-version": version[:12]}},
        "spec": {
            "backoffLimit": 0,
            "ttlSecondsAfterFinished": 1800,
            "activeDeadlineSeconds": acceptance["deadline_seconds"] if acceptance else 100,
            "template": {
                "metadata": {"labels": {"app": "nexora-validation"}},
                "spec": {
                    "restartPolicy": "Never",
                    "automountServiceAccountToken": False,
                    "securityContext": {
                        "runAsNonRoot": True,
                        "runAsUser": 65534,
                        "runAsGroup": 65534,
                        "fsGroup": 65534,
                        "seccompProfile": {"type": "RuntimeDefault"},
                        **(
                            {"appArmorProfile": {"type": "Localhost", "localhostProfile": profile}}
                            if (profile := settings().validation_apparmor_profile)
                            else {}
                        ),
                    },
                    "initContainers": [
                        {
                            **base,
                            "name": "source",
                            "command": ["python", "-c", INIT],
                            "volumeMounts": [
                                {"name": "input", "mountPath": "/input", "readOnly": True},
                                {"name": "workspace", "mountPath": "/workspace"},
                            ],
                        }
                    ],
                    "containers": [
                        {
                            **base,
                            "name": "validate",
                            "workingDir": "/workspace",
                            "command": ["python", "-c", HARNESS, json.dumps(examples)],
                            "env": env,
                            "volumeMounts": [
                                {"name": "workspace", "mountPath": "/workspace", "readOnly": True},
                                {"name": "tmp", "mountPath": "/tmp"},
                            ],
                        }
                    ],
                    "volumes": [
                        {"name": "input", "configMap": {"name": name}},
                        {"name": "workspace", "emptyDir": {"medium": "Memory", "sizeLimit": "16Mi"}},
                        {"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": scratch}},
                    ],
                },
            },
        },
    }


def validate_runtime(files, acceptance=None):
    """acceptance: optional output of acceptance_options(); adds the spec's API and browser tests to the same Job."""
    from backend.schemas.acceptance import HttpExpectation

    started = time.perf_counter()
    cfg = settings()
    if not re.fullmatch(r"[^\s]+@sha256:[a-f0-9]{64}", cfg.validation_image):
        return {
            "status": "unavailable",
            "executor": "kubernetes",
            "detail": "Configure an immutable Kubernetes validation image digest. No source was executed.",
        }
    for path in files:
        safe_path(path)
    manifest = json.loads(files.get("NEXORA_SCOPE.json", "{}"))
    examples = [
        HttpExpectation.model_validate(item).model_dump()
        for item in manifest.get("approved_scope", {}).get("acceptance_checks", [])
    ]
    payload = gzip.compress(json.dumps(files).encode())
    if len(payload) > 600000 or len(examples) > 20 or len(json.dumps(examples)) > 30000:
        raise ValueError("Artifact exceeds the bounded Kubernetes validation limit")
    name, namespace = "validate-" + uuid.uuid4().hex[:20], cfg.validation_namespace
    evidence = {
        "executor": "kubernetes",
        "namespace": namespace,
        "job_name": name,
        "runner_image": cfg.validation_image,
        "content_hash": content_hash(files),
        "approved_examples": len(examples),
        **({"acceptance_spec": acceptance["spec_id"]} if acceptance else {}),
    }
    core = batch = None
    created = False
    try:
        core, batch = validation_client()
        active = batch.list_namespaced_job(namespace, label_selector="app=nexora-validation", _request_timeout=8)
        if sum(bool(j.status.active) for j in active.items) >= 2:
            return {
                **evidence,
                "status": "unavailable",
                "detail": "Two validation Jobs are already active; retry after they finish",
            }
        core.create_namespaced_config_map(
            namespace,
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {"name": name},
                "binaryData": {"source.gz": base64.b64encode(payload).decode()},
            },
            _request_timeout=10,
        )
        job = batch.create_namespaced_job(
            namespace, job_spec(name, cfg.validation_image, examples, evidence["content_hash"], acceptance),
            _request_timeout=10,
        )
        created = True
        evidence["job_uid"] = job.metadata.uid
        core.patch_namespaced_config_map(
            name,
            namespace,
            {
                "metadata": {
                    "ownerReferences": [
                        {
                            "apiVersion": "batch/v1",
                            "kind": "Job",
                            "name": name,
                            "uid": job.metadata.uid,
                            "controller": True,
                        }
                    ]
                }
            },
            _request_timeout=8,
        )
        wait = cfg.validation_timeout_seconds
        if acceptance:
            wait = max(wait, acceptance["deadline_seconds"] + 40)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            job = batch.read_namespaced_job_status(name, namespace, _request_timeout=8)
            if job.status.succeeded or job.status.failed:
                break
            time.sleep(1)
        else:
            batch.delete_namespaced_job(name, namespace, propagation_policy="Foreground", _request_timeout=8)
            return {**evidence, "status": "failed", "timed_out": True, "detail": "Kubernetes validation deadline exceeded"}
        pods = core.list_namespaced_pod(namespace, label_selector="job-name=" + name, _request_timeout=8).items
        output, statuses = "", []
        for pod in pods:
            try:
                output += core.read_namespaced_pod_log(
                    pod.metadata.name,
                    namespace,
                    container="validate",
                    limit_bytes=32000 if acceptance else 16000,
                    _request_timeout=8,
                )
            except Exception:
                output += "Validation container logs unavailable; inspect pod events. "
            statuses.append(
                {
                    "pod": pod.metadata.name,
                    "node": pod.spec.node_name,
                    "phase": pod.status.phase,
                    "image_ids": [c.image_id for c in (pod.status.container_statuses or [])],
                }
            )
        stages = parse_stages(output)
        # activeDeadlineSeconds ends the pod before the harness can print its summary.
        timed_out = any(
            getattr(condition, "reason", None) == "DeadlineExceeded" for condition in (job.status.conditions or [])
        )
        passed = (
            bool(job.status.succeeded)
            and "NEXORA_SMOKE_PASSED" in output
            and ("NEXORA_APPROVED_EXAMPLES_PASSED: " + str(len(examples))) in output
            and (stage_verdict(stages, acceptance) if acceptance else True)
        )
        return {
            **evidence,
            "status": "passed" if passed else "failed",
            "stages": stages,
            "timed_out": timed_out,
            "detail": "Kubernetes Job: pytest, live HTTP startup and independent approved response examples"
            + ("; hand-written API and browser acceptance tests of spec " + acceptance["spec_id"] if acceptance else ""),
            "pods": statuses,
            "output": redact(output[-16000:]),
            "duration_seconds": round(time.perf_counter() - started, 3),
            "isolation": "restricted pod, no service-account token, deny-all network policy, read-only source/root, bounded resources",
            "limits": "Observed tests and response examples do not prove arbitrary semantic correctness.",
        }
    except Exception as exc:
        return {
            **evidence,
            "status": "unavailable",
            "detail": f"Kubernetes validation unavailable ({type(exc).__name__}); inspect validation namespace and RBAC",
        }
    finally:
        if core and not created:
            try:
                core.delete_namespaced_config_map(name, namespace, _request_timeout=5)
            except Exception:
                pass
