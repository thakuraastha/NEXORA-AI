"""Real restricted Kubernetes Job checks; explicitly selected integration tests."""

import json
import pytest
from backend.services.project_context import starter_files
from backend.services.artifact_validation import validate_runtime

# Each test runs a Job in a live cluster with the validation image (and reads its ollama Service): never in CI.
pytestmark = [pytest.mark.integration, pytest.mark.live]


@pytest.mark.parametrize("template", ["fastapi-hello", "fastapi-tasks", "fastapi-notes", "fastapi-web"])
def test_trusted_artifact_starts_in_kubernetes_job(template):
    result = validate_runtime(starter_files(template))
    assert result["status"] == "passed", result
    assert "NEXORA_SMOKE_PASSED" in result["output"]


def test_independent_response_example_rejects_self_confirming_tests():
    files = starter_files("fastapi-hello")
    files["NEXORA_SCOPE.json"] = json.dumps(
        {
            "approved_scope": {
                "acceptance_checks": [
                    {
                        "method": "GET",
                        "path": "/",
                        "status": 200,
                        "expected_json": {"message": "exact developer request"},
                    }
                ]
            }
        }
    )
    result = validate_runtime(files)
    assert result["status"] == "failed"
    assert "2 passed" in result["output"]  # generated tests pass, approved behavior does not
    assert "Approved response JSON mismatch" in result["output"]


def test_multi_file_app_imports_and_runs_in_isolation():
    files = starter_files("fastapi-hello")
    files["app/helpers.py"] = 'def message():\n    return "connected helper"\n'
    files["app/main.py"] = (
        files["app/main.py"]
        .replace("from fastapi import FastAPI", "from app.helpers import message\nfrom fastapi import FastAPI")
        .replace('"message": "Hello from NEXORA AI"', '"message": message()')
    )
    files["NEXORA_SCOPE.json"] = json.dumps(
        {
            "approved_scope": {
                "acceptance_checks": [
                    {"method": "GET", "path": "/", "status": 200, "expected_json": {"message": "connected helper"}}
                ]
            }
        }
    )
    result = validate_runtime(files)
    assert result["status"] == "passed", result
    assert result["approved_examples"] == 1


def test_job_cannot_read_cluster_token_or_reach_model_service():
    from backend.services.artifact_validation import validation_client
    core, _ = validation_client()
    ip = core.read_namespaced_service('ollama', 'nexora').spec.cluster_ip
    files = starter_files('fastapi-hello')
    files['tests/test_isolation.py'] = "from pathlib import Path\nimport socket\n\ndef test_isolation():\n    assert not Path('/var/run/secrets/kubernetes.io/serviceaccount/token').exists()\n    sock=socket.socket();sock.settimeout(1)\n    try:\n        connected=sock.connect_ex((" + repr(ip) + ",11434)) == 0\n    finally:\n        sock.close()\n    assert not connected\n"
    result = validate_runtime(files)
    assert result['status'] == 'passed', result
    assert result['executor'] == 'kubernetes'


def test_broken_browser_javascript_is_rejected_in_kubernetes():
    files = starter_files("fastapi-web")
    files["web/assets/app.js"] = "const broken = ;"
    result = validate_runtime(files)
    assert result["status"] == "failed", result
    assert "JavaScript syntax failed" in result["output"]
