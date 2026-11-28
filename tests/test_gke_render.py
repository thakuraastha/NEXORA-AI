import argparse

import pytest
import yaml

from scripts.render_gke import pinned_image, render


def test_cloud_bundle_has_no_mac_dependencies_or_public_services():
    image = "example-docker.pkg.dev/example/workspace/platform@sha256:" + "a" * 64
    documents = render(image, image, "https://example.grafana.net/d/nexora")
    encoded = yaml.safe_dump_all(documents)
    assert "host.lima.internal" not in encoded
    assert "localhostProfile" not in encoded
    assert "PLATFORM_IMAGE" not in encoded
    assert not any(d["kind"] == "Secret" for d in documents)
    for item in documents:
        if item["kind"] == "Service":
            assert item["spec"].get("type", "ClusterIP") == "ClusterIP"
        if item["kind"] == "Deployment":
            pod = item["spec"]["template"]["spec"]
            assert pod["securityContext"]["appArmorProfile"] == {"type": "RuntimeDefault"}
    backend = next(d for d in documents if d["kind"] == "Deployment" and d["metadata"]["name"] == "nexora-backend")
    assert backend["spec"]["replicas"] == 1
    assert backend["spec"]["strategy"]["type"] == "Recreate"
    ollama = next(d for d in documents if d["kind"] == "Deployment" and d["metadata"]["name"] == "ollama")
    assert ollama["spec"]["replicas"] == 0
    config = next(d for d in documents if d["kind"] == "ConfigMap")
    assert config["data"]["OLLAMA_URL"] == "http://ollama:11434"


@pytest.mark.parametrize("image", ["localhost/platform:latest", "example.com/team/platform:latest",
                                         "localhost/platform@sha256:" + "a" * 64])
def test_cloud_images_must_be_pullable_and_immutable(image):
    with pytest.raises(argparse.ArgumentTypeError):
        pinned_image(image)
