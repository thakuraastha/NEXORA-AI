import subprocess
import sys
import yaml
from backend.services.github_service import GitHubService
from backend.core.config import ROOT


def test_workflow_publication_is_gated():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    steps = workflow["jobs"]["verify"]["steps"]
    names = [s.get("name") for s in steps]
    assert "Pytest" in names
    publish = workflow["jobs"]["publish"]
    assert "verify" in publish["needs"]
    assert "platform-security" in publish["needs"]
    assert "github.event_name == 'push'" in publish["if"]
    assert "github.ref == 'refs/heads/main'" in publish["if"]
    assert workflow["jobs"]["verify"]["permissions"]["packages"] == "read"
    assert publish["permissions"]["packages"] == "write"
    assert not any(s.get("continue-on-error") for s in steps)
    cd = (ROOT / ".github/workflows/deploy.yml").read_text()
    assert "github.event.workflow_run.head_repository.full_name == github.repository" in cd
    delivery = yaml.safe_load(cd)
    assert delivery["permissions"]["deployments"] == "write"
    assert delivery["jobs"]["prepare-delivery"]["runs-on"] == "ubuntu-24.04"
    assert "state=pending" in cd
    assert "nexora-local-release" in cd
    assert "MINIKUBE_KUBECONFIG_PATH" not in cd
    assert "NEXORA_ADMIN_TOKEN" not in cd
    assert "self-hosted" not in cd


def test_failing_test_exits_nonzero(tmp_path):
    path = tmp_path / "test_failure.py"
    path.write_text("def test_failure():\n    assert False\n")
    result = subprocess.run([sys.executable, "-m", "pytest", "-q", str(path)], capture_output=True)
    assert result.returncode == 1


def test_untrusted_run_never_gets_image():
    gh = object.__new__(GitHubService)
    gh.repo = "owner/repo"
    run = {
        "id": 1,
        "name": "NEXORA CI",
        "head_sha": "a" * 40,
        "head_branch": "main",
        "status": "completed",
        "html_url": "https://github.com/owner/repo/actions/runs/1",
        "event": "pull_request",
        "conclusion": "success",
        "head_repository": {"full_name": "owner/repo"},
    }
    assert gh.normalize(run)["image_reference"] is None
    run["event"] = "push"
    assert gh.normalize(run)["image_reference"].endswith("a" * 40)


def test_platform_publish_preserves_root(monkeypatch):
    from types import SimpleNamespace
    from backend.core.security import content_hash

    files = {"app/main.py": 'print("reviewed")', "README.md": "# Generated app"}
    project = SimpleNamespace(id=1, name="reviewed-app", files=files, approved_hash=content_hash(files))
    body = SimpleNamespace(content_hash=content_hash(files), branch="reviewed-branch")
    calls = []

    def request(method, path, **kwargs):
        calls.append((method, path, kwargs))
        if path == "git/ref/heads/main":
            return {"object": {"sha": "base"}}
        if path == "git/commits/base":
            return {"tree": {"sha": "base-tree"}}
        if path == "git/trees/base-tree":
            return {"tree": [{"path": "backend/main.py"}]}
        if path == "pulls":
            return {"html_url": "https://github.com/owner/repo/pull/1"}
        return {"sha": "created"}

    gh = object.__new__(GitHubService)
    gh.request = request
    result = gh.publish(project, body)
    assert result["branch"] == "reviewed-branch"
    tree = next(kwargs["json"] for method, path, kwargs in calls if method == "POST" and path == "git/trees")
    paths = {entry["path"] for entry in tree["tree"]}
    assert paths == {
        "generated_projects/reviewed-app/app/main.py",
        "generated_projects/reviewed-app/README.md",
        ".nexora/project.json",
    }
