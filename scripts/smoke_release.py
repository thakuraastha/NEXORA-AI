"""Read-only, repeatable smoke check using restricted kubeconfig. Never starts a release."""

import json
from backend.services.kubernetes_service import KubernetesService, healthy


def main():
    kube = KubernetesService(write=True)
    current = kube.raw("nexora-app")
    if not healthy(current):
        raise SystemExit("Deployment is not healthy")
    result = kube.smoke("nexora-app")
    print(
        json.dumps(
            {
                "deployment": "nexora-app",
                "image": current["spec"]["template"]["spec"]["containers"][0]["image"],
                "smoke": result,
            }
        )
    )


if __name__ == "__main__":
    main()
