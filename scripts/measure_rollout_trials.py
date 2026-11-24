"""Observed controller trials in the experiment namespace, never a human baseline."""

import copy
import json
import os
from pathlib import Path
import random
import tempfile
import time
from datetime import datetime, timezone
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from backend.core.config import ROOT
from backend.core.database import Base
from backend.services.kubernetes_service import healthy
from backend.services.rollback_service import restore, wait_healthy
from scripts.run_ablations import controller, NAMESPACE

NAME = "table-iv-fixture"
SOURCE = '''import os
from fastapi import FastAPI
from fastapi.responses import JSONResponse
app=FastAPI()
@app.get('/health')
def health():
    return JSONResponse({'status':'ok' if os.getenv('FAULT')!='readiness' else 'injected'}, status_code=503 if os.getenv('FAULT')=='readiness' else 200)
'''


def run():
    if os.getenv("NEXORA_ABLATION_NAMESPACE") != NAMESPACE:
        raise RuntimeError("Explicit experiment namespace required")
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = ROOT / "data/experiments"
    out.mkdir(exist_ok=True)
    report = {
        "run_id": run_id,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "scope": "Single-node warm-image controller fixtures, 12s experiment rollout deadline; not production MTTR or human performance",
        "definitions": {
            "recovery_seconds": "Monotonic time immediately before fault patch through exact previous-template ready rollout and independent /health verification",
            "classification": "Healthy trial must become ready and pass HTTP health; injected faulty candidate must fail complete-rollout verification",
            "censoring": "Failed recoveries have no finite recovery time and remain reported failures",
        },
        "trials": [],
    }
    with tempfile.TemporaryDirectory() as directory:
        kube = controller(Path(directory))
        image = kube.raw("fixture")["spec"]["template"]["spec"]["containers"][0]["image"]
        cm = {"metadata": {"name": NAME}, "data": {"main.py": SOURCE, "__init__.py": ""}}
        kube.core.create_namespaced_config_map(NAMESPACE, cm, _request_timeout=10)
        original = copy.deepcopy(kube.raw("fixture"))
        original = {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": NAME}, "spec": original["spec"]}
        spec = original["spec"]
        spec["replicas"] = 1
        spec["selector"] = {"matchLabels": {"app": NAME}}
        spec["strategy"] = {"type": "RollingUpdate", "rollingUpdate": {"maxUnavailable": 0, "maxSurge": 1}}
        spec["progressDeadlineSeconds"] = 60
        spec["template"]["metadata"] = {"labels": {"app": NAME}}
        pod = spec["template"]["spec"]
        pod["volumes"] = [{"name": "source", "configMap": {"name": NAME}}]
        pod["containers"][0]["image"] = image
        kube.apps.create_namespaced_deployment(NAMESPACE, original, _request_timeout=10)
        kube.core.create_namespaced_service(NAMESPACE, {"metadata": {"name": NAME}, "spec": {"selector": {"app": NAME}, "ports": [{"name": "http", "port": 8000, "targetPort": "http"}]}}, _request_timeout=10)
        kube.rollout_timeout = 45
        wait_healthy(kube, NAME)
        engine = create_engine("sqlite:///" + str(out / ("table-iv-" + run_id + ".sqlite")))
        Base.metadata.create_all(engine)
        factory = sessionmaker(engine, expire_on_commit=False)
        scenarios = [kind for kind in ["healthy", "readiness", "crash", "image_pull"] for _ in range(5)]
        random.Random(42).shuffle(scenarios)
        for index, kind in enumerate(scenarios):
            kube.rollout_timeout = 45
            before = wait_healthy(kube, NAME)
            previous = copy.deepcopy(before["spec"]["template"])
            candidate = copy.deepcopy(previous)
            candidate["metadata"].setdefault("annotations", {})["nexora.ai/trial"] = f"{run_id}-{index}"
            app = candidate["spec"]["containers"][0]
            if kind == "readiness":
                app["env"] = [{"name": "FAULT", "value": "readiness"}]
            elif kind == "crash":
                app["command"] = ["python", "-c", "raise ModuleNotFoundError('NEXORA controlled missing module fixture')"]
            elif kind == "image_pull":
                app["image"] = "registry.invalid/nexora/absent:" + run_id
                app["imagePullPolicy"] = "Always"
            row = {"trial": index, "scenario": kind, "started_at": datetime.now(timezone.utc).isoformat()}
            kube.acquire(NAME)
            try:
                started = time.monotonic()
                kube.patch(NAME, {"spec": {"template": candidate}})
                kube.rollout_timeout = 12
                try:
                    wait_healthy(kube, NAME)
                    kube.smoke(NAME)
                    observed = "healthy"
                except (TimeoutError, RuntimeError):
                    observed = "failed"
                detected = time.monotonic()
                row.update(observed=observed, classification_correct=observed == ("healthy" if kind == "healthy" else "failed"), detection_seconds=round(detected - started, 4))
                row["pod_evidence"] = kube.failure_details(NAME)
                if kind != "healthy":
                    kube.rollout_timeout = 45
                    with factory() as db:
                        result = restore(kube, NAME, db, "Observed isolated " + kind + " trial", previous, str(index))
                    final = kube.raw(NAME)
                    verified = result["status"] == "recovered" and healthy(final) and final["spec"]["template"]["spec"]["containers"] == previous["spec"]["containers"]
                    if verified:
                        kube.smoke(NAME)
                    row.update(recovery=result, verified=verified, restore_seconds=round(time.monotonic() - detected, 4), recovery_seconds=round(time.monotonic() - started, 4) if verified else None)
                report["trials"].append(row)
                print(json.dumps({key: value for key, value in row.items() if key != "pod_evidence"}), flush=True)
                (out / ("table-iv-" + run_id + ".json")).write_text(json.dumps(report, indent=2))
            finally:
                kube.release()
        report["completed_at"] = datetime.now(timezone.utc).isoformat()
        (out / "table-iv-latest.json").write_text(json.dumps(report, indent=2))
        engine.dispose()
        print("Completed observed controller trials", flush=True)


if __name__ == "__main__":
    run()
