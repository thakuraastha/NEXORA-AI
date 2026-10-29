#!/usr/bin/env python3
"""Inject one controlled local-image failure into the dedicated nexora test namespace.
Run only after bootstrapping the trusted sample and building the failure image.
"""

import argparse
import json
from backend.core.config import settings
from backend.core.database import SessionLocal, initialize
from backend.services.kubernetes_service import KubernetesService
from backend.services.rollback_service import deploy


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--confirm-test-namespace", action="store_true", required=True)
    args = parser.parse_args()
    if not args.confirm_test_namespace or settings().kube_namespace != "nexora":
        parser.error("Only the dedicated nexora test namespace is supported")
    settings().rollout_timeout = 30
    initialize()
    kube = KubernetesService(write=True)
    baseline = kube.raw("nexora-app")
    print("Testing restoration of", baseline["spec"]["template"]["spec"]["containers"][0]["image"], flush=True)
    with SessionLocal() as db:
        result = deploy(kube, "nexora-app", "nexora-controlled-failure:local", db)
    print(json.dumps(result), flush=True)
    if result.get("recovery", {}).get("status") != "recovered":
        raise SystemExit("Recovery was not verified")


if __name__ == "__main__":
    main()
