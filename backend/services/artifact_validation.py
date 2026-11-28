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
import json, subprocess, sys, time, urllib.request
from pathlib import Path
from html.parser import HTMLParser
for source in sorted(Path('web').rglob('*.js')) if Path('web').is_dir() else []:
    checked = subprocess.run(['node', '--check', '--input-type=module'], input=source.read_text(), capture_output=True, text=True, timeout=8)
    if checked.returncode:
        print('Browser JavaScript syntax failed: ' + str(source) + '\n' + checked.stderr[-2000:], flush=True)
        sys.exit(1)
tests = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider'], capture_output=True, text=True, timeout=50)
print(tests.stdout[-10000:] + tests.stderr[-2000:], flush=True)
if tests.returncode: sys.exit(1)
server = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8080'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    for attempt in range(60):
        try:
            with urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=1) as response:
                assert response.status == 200
                assert json.load(response).get('status') == 'ok'
            with urllib.request.urlopen('http://127.0.0.1:8080/openapi.json', timeout=2) as response:
                assert json.load(response)['paths']
            print('NEXORA_SMOKE_PASSED', flush=True)
            break
        except Exception:
            if server.poll() is not None: raise RuntimeError('Application process exited')
            time.sleep(.1)
    else: raise RuntimeError('Application startup timed out')
    if Path('web/index.html').is_file():
        with urllib.request.urlopen('http://127.0.0.1:8080/', timeout=3) as response:
            assert response.status == 200 and 'text/html' in response.headers.get('Content-Type', '')
            page = response.read().decode()
        class Assets(HTMLParser):
            def handle_starttag(self, tag, attrs):
                values = dict(attrs)
                if tag in {'script', 'link', 'img', 'source'}:
                    reference = values.get('src') or values.get('href')
                    if reference:
                        assert reference.startswith('/assets/') and '..' not in reference and not reference.startswith('//'), 'External or escaped browser asset'
                        with urllib.request.urlopen('http://127.0.0.1:8080' + reference, timeout=3) as response:
                            assert response.status == 200 and response.read(), 'Missing browser asset'
        Assets().feed(page)
        print('NEXORA_WEB_ASSETS_PASSED', flush=True)
    cases = json.loads(sys.argv[1])
    for case in cases:
        import urllib.error
        payload = json.dumps(case['request_json']).encode() if case.get('request_json') is not None else None
        request = urllib.request.Request('http://127.0.0.1:8080' + case['path'], data=payload, method=case['method'], headers={'Content-Type': 'application/json'})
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
finally:
    # Cleanup must not turn passed checks into a failure: some restricted runtimes refuse
    # SIGTERM to the child (EPERM), and the Job's container is torn down regardless.
    try:
        server.terminate()
        server.wait(timeout=3)
    except (PermissionError, ProcessLookupError, subprocess.TimeoutExpired) as exc:
        print('NEXORA_CLEANUP_NOTE: ' + type(exc).__name__, flush=True)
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


def job_spec(name, image, examples, version):
    security = {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}}
    base = {
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "securityContext": security,
        "resources": {"requests": {"cpu": "100m", "memory": "128Mi"}, "limits": {"cpu": "1", "memory": "512Mi"}},
    }
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "labels": {"app": "nexora-validation", "source-version": version[:12]}},
        "spec": {
            "backoffLimit": 0,
            "ttlSecondsAfterFinished": 1800,
            "activeDeadlineSeconds": 100,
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
                            "env": [
                                {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
                                {"name": "PYTHONPATH", "value": "/workspace"},
                            ],
                            "volumeMounts": [
                                {"name": "workspace", "mountPath": "/workspace", "readOnly": True},
                                {"name": "tmp", "mountPath": "/tmp"},
                            ],
                        }
                    ],
                    "volumes": [
                        {"name": "input", "configMap": {"name": name}},
                        {"name": "workspace", "emptyDir": {"medium": "Memory", "sizeLimit": "16Mi"}},
                        {"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": "64Mi"}},
                    ],
                },
            },
        },
    }


def validate_runtime(files):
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
            namespace, job_spec(name, cfg.validation_image, examples, evidence["content_hash"]), _request_timeout=10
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
        deadline = time.monotonic() + cfg.validation_timeout_seconds
        while time.monotonic() < deadline:
            job = batch.read_namespaced_job_status(name, namespace, _request_timeout=8)
            if job.status.succeeded or job.status.failed:
                break
            time.sleep(1)
        else:
            batch.delete_namespaced_job(name, namespace, propagation_policy="Foreground", _request_timeout=8)
            return {**evidence, "status": "failed", "detail": "Kubernetes validation deadline exceeded"}
        pods = core.list_namespaced_pod(namespace, label_selector="job-name=" + name, _request_timeout=8).items
        output, statuses = "", []
        for pod in pods:
            try:
                output += core.read_namespaced_pod_log(
                    pod.metadata.name, namespace, container="validate", limit_bytes=16000, _request_timeout=8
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
        passed = (
            bool(job.status.succeeded)
            and "NEXORA_SMOKE_PASSED" in output
            and ("NEXORA_APPROVED_EXAMPLES_PASSED: " + str(len(examples))) in output
        )
        return {
            **evidence,
            "status": "passed" if passed else "failed",
            "detail": "Kubernetes Job: pytest, live HTTP startup and independent approved response examples",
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
