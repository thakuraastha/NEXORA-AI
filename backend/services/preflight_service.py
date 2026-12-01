"""Read-only checks before changing a deployment. Unknown capacity is a blocking result."""

import httpx
from kubernetes import client


def quantity(value):
    from kubernetes.utils.quantity import parse_quantity

    return float(parse_quantity(value))


def preflight(gh, kube, name, image):
    checks = []

    def check(label, action):
        try:
            detail = action()
            checks.append({"check": label, "passed": True, "detail": detail})
        except Exception as exc:
            checks.append(
                {
                    "check": label,
                    "passed": False,
                    "detail": f"{type(exc).__name__}: inspect credentials, image, RBAC or cluster capacity",
                }
            )

    check("trusted_image", lambda: gh.verify_image(image) or "Successful trusted CI verified")

    def registry():
        repository = image.split("ghcr.io/", 1)[1].rsplit(":", 1)[0]
        sha = image.rsplit(":", 1)[1]
        # GitHubService keeps its request headers on .headers (it has no .client); reading .client raised
        # AttributeError, so this check failed and every release was refused (found live, 2 Dec).
        credential = gh.headers["Authorization"].removeprefix("Bearer ")
        with httpx.Client(timeout=15) as transport:
            auth = transport.get(
                "https://ghcr.io/token",
                params={"service": "ghcr.io", "scope": f"repository:{repository}:pull"},
                auth=("nexora", credential),
            )
            auth.raise_for_status()
            token = auth.json()["token"]
            result = transport.head(
                f"https://ghcr.io/v2/{repository}/manifests/{sha}",
                headers={
                    "Authorization": "Bearer " + token,
                    "Accept": "application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json",
                },
            )
            result.raise_for_status()
            return "Registry manifest is accessible; node pull credentials are checked separately"

    check("registry_access", registry)
    current = {}

    def connectivity():
        current.update(kube.raw(name))
        return "Deployment and API reachable"

    check("cluster_connection", connectivity)

    def permissions():
        api = client.AuthorizationV1Api(kube.api_client)
        for group, resource, verb in [
            ("apps", "deployments", "patch"),
            ("", "pods", "list"),
            ("", "services/proxy", "get"),
            ("coordination.k8s.io", "leases", "create"),
            ("coordination.k8s.io", "leases", "delete"),
        ]:
            review = api.create_self_subject_access_review(
                {
                    "apiVersion": "authorization.k8s.io/v1",
                    "kind": "SelfSubjectAccessReview",
                    "spec": {
                        "resourceAttributes": {
                            # The operation lock Lease lives in the platform namespace for every environment.
                            "namespace": getattr(kube, "lease_namespace", kube.namespace)
                            if resource == "leases"
                            else kube.namespace,
                            "group": group,
                            "resource": resource,
                            "verb": verb,
                            **(
                                {"name": name + ":http" if resource == "services/proxy" else name}
                                if resource in {"deployments", "services/proxy"}
                                else {"name": "nexora-operation-lock"}
                                if resource == "leases" and verb == "delete"
                                else {}
                            ),
                        }
                    },
                },
                _request_timeout=10,
            )
            if not review.status.allowed:
                raise ValueError("Missing " + verb + " " + resource)
        return "Required namespace actions allowed"

    check("permissions", permissions)

    def capacity():
        from backend.services.kubernetes_service import healthy

        if not healthy(current):
            raise ValueError("Existing release is not healthy")
        nodes = kube.core.list_node(_request_timeout=10).items
        pods = kube.core.list_pod_for_all_namespaces(_request_timeout=10).items
        requests = current["spec"]["template"]["spec"]["containers"][0].get("resources", {}).get("requests", {})
        cpu = quantity(requests.get("cpu", "0"))
        memory = quantity(requests.get("memory", "0"))
        if not cpu or not memory:
            raise ValueError("Resource requests must be explicit")
        for node in nodes:
            if node.spec.unschedulable or node.spec.taints:
                continue
            if not any(c.type == "Ready" and c.status == "True" for c in node.status.conditions):
                continue
            used_cpu = used_memory = 0
            for pod in pods:
                if pod.spec.node_name != node.metadata.name or pod.status.phase in {"Succeeded", "Failed"}:
                    continue

                def requested(containers, resource):
                    return [
                        quantity(
                            ((container.resources.requests if container.resources else {}) or {}).get(resource, "0")
                        )
                        for container in containers
                    ]

                used_cpu += max(
                    sum(requested(pod.spec.containers, "cpu")),
                    max(requested(pod.spec.init_containers or [], "cpu") or [0]),
                ) + quantity((pod.spec.overhead or {}).get("cpu", "0"))
                used_memory += max(
                    sum(requested(pod.spec.containers, "memory")),
                    max(requested(pod.spec.init_containers or [], "memory") or [0]),
                ) + quantity((pod.spec.overhead or {}).get("memory", "0"))
            if (
                quantity(node.status.allocatable["cpu"]) - used_cpu >= cpu
                and quantity(node.status.allocatable["memory"]) - used_memory >= memory
            ):
                return "One surge pod fits based on resource requests; scheduler remains authoritative"
        raise ValueError("No ready node has surge capacity")

    check("surge_capacity", capacity)

    def pull_secret():
        references = current.get("spec", {}).get("template", {}).get("spec", {}).get("imagePullSecrets", [])
        if not references:
            raise ValueError("Private registry release requires configured imagePullSecrets")
        return "Pull secret references configured; actual pull verified during rollout"

    check("pull_secret", pull_secret)
    return {"passed": all(item["passed"] for item in checks), "checks": checks, "image": image}
