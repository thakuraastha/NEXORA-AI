"""Verify a platform Deployment's exact image, running digest, readiness and HTTP health."""
import argparse
import json
import subprocess
import urllib.error
import urllib.request


def get(*args):
    return json.loads(subprocess.check_output(["kubectl", "-n", "nexora", *args, "-o", "json"], timeout=20))


def verify(name, image, container):
    value = get("get", "deployment", name)
    count = value["spec"].get("replicas", 1)
    status = value.get("status", {})
    if count < 1 or status.get("observedGeneration", 0) < value["metadata"]["generation"] or any(
        status.get(field, 0) != count for field in ["replicas", "updatedReplicas", "readyReplicas", "availableReplicas"]
    ):
        raise ValueError(f"{name}: readiness not verified")
    containers = value["spec"]["template"]["spec"]["containers"]
    if next(c["image"] for c in containers if c["name"] == container) != image:
        raise ValueError(f"{name}: approved image differs from live template")
    labels = ",".join(k + "=" + v for k, v in value["spec"]["selector"]["matchLabels"].items())
    pods = get("get", "pods", "-l", labels)["items"]
    # Evicted/Failed and Succeeded pods keep their labels until garbage-collected; they are history.
    live = [p for p in pods if not p["metadata"].get("deletionTimestamp")
            and p.get("status", {}).get("phase") not in ("Failed", "Succeeded")]
    if len(live) != count:
        raise ValueError(f"{name}: running pod count differs from approved replicas")
    digest = image.split("@", 1)[1]
    for pod in live:
        state = next(s for s in pod.get("status", {}).get("containerStatuses", []) if s["name"] == container)
        if not state.get("ready") or not state.get("imageID", "").endswith(digest):
            raise ValueError(f"{name}: running image digest or readiness differs from approval")
    service = get("get", "service", name)
    port = service["spec"]["ports"][0]["port"]
    path = "/health" if container == "api" else "/_stcore/health"
    base = f"http://{service['spec']['clusterIP']}:{port}"
    with urllib.request.urlopen(base + path, timeout=10) as response:
        if response.status != 200:
            raise ValueError(f"{name}: HTTP smoke check failed")
    result = {"deployment": name, "image": image, "replicas": count, "digest_verified": True, "http": "passed"}
    if container == "api":
        # A running, 200-answering backend is not enough: its business logic must give correct results.
        try:
            with urllib.request.urlopen(base + "/api/selftest", timeout=90) as response:
                body = json.loads(response.read())
        except urllib.error.HTTPError as exc:
            body = json.loads(exc.read() or b"{}")
        if not body.get("passed"):
            failed = [c["name"] for c in body.get("checks", []) if not c.get("passed")]
            raise ValueError(f"{name}: functional self-test failed: {failed}")
        result["functional_selftest"] = "passed"
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("image")
    parser.add_argument("container", choices=["api", "ui"])
    args = parser.parse_args()
    if "@sha256:" not in args.image:
        parser.error("A digest-pinned image is required")
    print(json.dumps(verify(args.name, args.image, args.container)))
