import os
from pathlib import Path
import subprocess
import pytest


@pytest.mark.integration
def test_container_build_and_health():
    if os.getenv("NEXORA_DOCKER_TEST") != "1":
        pytest.skip("Set NEXORA_DOCKER_TEST=1 after starting Docker")
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        ["docker", "build", "-t", "nexora-integration:local", str(root / "templates/fastapi-tasks")],
        check=True,
        timeout=300,
    )
    container = subprocess.check_output(
        [
            "docker",
            "run",
            "-d",
            "--memory=256m",
            "--cpus=1",
            "--pids-limit=64",
            "--network=none",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=32m",
            "nexora-integration:local",
        ],
        text=True,
    ).strip()
    try:
        import time

        for _ in range(20):
            check = subprocess.run(
                [
                    "docker",
                    "exec",
                    container,
                    "python",
                    "-c",
                    'import urllib.request; assert urllib.request.urlopen("http://127.0.0.1:8000/health").status == 200',
                ],
                capture_output=True,
            )
            if check.returncode == 0:
                return
            time.sleep(1)
        pytest.fail("Container health did not pass")
    finally:
        subprocess.run(["docker", "rm", "-f", container], check=True, capture_output=True)


@pytest.mark.integration
@pytest.mark.live
def test_real_cluster_readiness():
    if os.getenv("NEXORA_KUBE_TEST") != "1":
        pytest.skip("Set NEXORA_KUBE_TEST=1 with configured cluster")
    from backend.services.kubernetes_service import KubernetesService

    kube = KubernetesService()
    assert kube.summarize(kube.raw("nexora-app"))["status"] == "healthy"


@pytest.mark.integration
@pytest.mark.live
def test_real_github_runs():
    if os.getenv("NEXORA_GITHUB_TEST") != "1":
        pytest.skip("Set NEXORA_GITHUB_TEST=1 with configured GitHub repository")
    from backend.services.github_service import GitHubService

    assert isinstance(GitHubService().runs(), list)
