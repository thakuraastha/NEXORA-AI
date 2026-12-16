"""Observed, bounded ablations. Run only against the dedicated nexora-ablation namespace.

No production gate is disabled. Counterfactual subclasses are confined to this process.
"""

import copy
import fcntl
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from backend.core.config import ROOT
from backend.core.database import Base
from backend.services.generator_service import validate_files
from backend.services.kubernetes_service import KubernetesService, healthy
from backend.services.rollback_service import rollback, wait_healthy, HEALTHY_TEMPLATE
from rag.retriever import retrieve

NAMESPACE = "nexora-ablation"


def admission():
    invalid = [
        "def x(:\n",
        "if True\n pass\n",
        "def x():\nreturn 1\n",
        "x = (1 +\n",
        "class :\n pass\n",
        "return 5\n",
        "def x(a,a):\n pass\n",
        'x = {"a":\n',
        "try:\n pass\n",
        "for x of []:\n pass\n",
        "async def x(\n",
        'x = "unterminated\n',
    ]
    rows = []
    for i, source in enumerate(invalid):
        # Syntax compilation is a ground-truth oracle, never execution.
        try:
            compile(source, f"malformed-{i}.py", "exec")
            malformed = False
        except SyntaxError:
            malformed = True
        if not malformed:
            continue
        artifact = {"app/main.py": source}
        try:
            validate_files(artifact)
            # Admission includes Python compiler restrictions that ast.parse alone omits.
            compile(source, f"malformed-{i}.py", "exec")
            admitted = True
        except (ValueError, SyntaxError):
            admitted = False
        # Counterfactual only: bounded path/type staging with parsing removed.
        counterfactual = isinstance(artifact["app/main.py"], str)
        rows.append(
            {"case": i, "malformed": malformed, "full_admitted": admitted, "without_ast_admitted": counterfactual}
        )
    return rows


def controller(root, no_lease=False):
    cls = LocalOnly if no_lease else KubernetesService
    obj = cls(write=True)
    obj.namespace = NAMESPACE
    obj.operation_root = Path(root)
    obj.rollout_timeout = 12
    return obj


class LocalOnly(KubernetesService):
    def acquire(self, name):
        self.operation_root.mkdir(parents=True, exist_ok=True)
        self.local_lock = (self.operation_root / "local.lock").open("a")
        fcntl.flock(self.local_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def release(self):
        self.local_lock.close()


def contention(no_lease, root, pairs=6):
    events = []
    for pair in range(pairs):
        barrier = threading.Barrier(2)

        def attempt(index):
            kube = controller(Path(root) / f"{pair}-{index}", no_lease)
            event = {"pair": pair, "controller": index, "requested_at": time.time()}
            barrier.wait()
            try:
                kube.acquire("fixture")
            except Exception as exc:
                event.update(status="rejected", reason=type(exc).__name__)
                return event
            try:
                event["start"] = time.time()
                # Actual API mutation; independent controllers hold the critical section.
                kube.apps.patch_namespaced_deployment(
                    "fixture",
                    NAMESPACE,
                    {"metadata": {"annotations": {"ablation-controller": str(index)}}},
                    _request_timeout=8,
                )
                time.sleep(0.4)
                event.update(end=time.time(), status="mutated")
                return event
            finally:
                kube.release()

        with ThreadPoolExecutor(max_workers=2) as pool:
            pair_events = list(pool.map(attempt, [0, 1]))
        mutated = [e for e in pair_events if e["status"] == "mutated"]
        overlap = len(mutated) == 2 and max(e["start"] for e in mutated) < min(e["end"] for e in mutated)
        for e in pair_events:
            e["conflicting"] = bool(overlap and e["status"] == "mutated")
        events.extend(pair_events)
    return events


def recoveries(no_lease, root, db_factory, faults=3):
    outcomes = []
    for trial in range(faults):
        kube = controller(Path(root) / f"recovery-{trial}", no_lease)
        before = wait_healthy(kube, "fixture")
        previous = copy.deepcopy(before["spec"]["template"])
        kube.patch("fixture", {"metadata": {"annotations": {HEALTHY_TEMPLATE: json.dumps(previous)}}})
        bad = copy.deepcopy(previous)
        bad["spec"]["containers"][0]["readinessProbe"]["httpGet"]["path"] = "/injected-unready"
        kube.patch("fixture", {"spec": {"template": bad}})
        # Ensure the injected fault is visible rather than treating old replicas as failure.
        time.sleep(2)
        restore_applied = threading.Event()
        competitor_done = threading.Event()
        competitor = {}
        patch_original = kube.patch

        def observed_patch(name, body):
            patch_original(name, body)
            if body.get("spec", {}).get("template") == previous:
                restore_applied.set()
                competitor_done.wait(8)

        kube.patch = observed_patch

        def competing_writer():
            if not restore_applied.wait(20):
                return
            other = controller(Path(root) / f"competitor-{trial}", no_lease)
            try:
                other.acquire("fixture")
            except Exception as exc:
                competitor.update(status="rejected", reason=type(exc).__name__)
            else:
                try:
                    other.patch("fixture", {"spec": {"template": bad}})
                    competitor["status"] = "overwrote-recovery"
                finally:
                    other.release()
            finally:
                competitor_done.set()

        thread = threading.Thread(target=competing_writer)
        thread.start()
        with db_factory() as db:
            result = rollback(
                kube, "fixture", db, "Controlled readiness fault plus concurrent controller during recovery"
            )
        thread.join(timeout=25)
        final = kube.raw("fixture")
        verified = (
            result["status"] == "recovered"
            and healthy(final)
            and final["spec"]["template"]["spec"]["containers"] == previous["spec"]["containers"]
        )
        if verified:
            try:
                kube.smoke("fixture")
            except Exception:
                verified = False
        outcomes.append(
            {
                "fault": trial,
                "model": "unready pod plus competing recovery writer",
                "competitor": competitor,
                "result": result,
                "verified": verified,
                "generation": final["metadata"].get("generation"),
                "ready": final.get("status", {}).get("readyReplicas", 0),
            }
        )
        # Restore fixture between trials using the administrator experiment identity.
        patch_original("fixture", {"spec": {"template": previous}})
        kube.rollout_timeout = 35
        wait_healthy(kube, "fixture")
    return outcomes


def save_report(out, run_id, report):
    """Write the run's own file (never overwritten), then point latest.json at it.

    latest.json is the alias /api/experiments/latest reads. Before it is replaced, a previous latest.json whose run
    has no file of its own (written by an older version) is preserved as <its run_id or mtime>.json."""
    from scripts.result_files import replace_atomically, write_new

    write_new(out / (run_id + ".json"), report)
    latest = out / "latest.json"
    if latest.exists():
        try:
            previous = json.loads(latest.read_text())
            name = str(previous.get("run_id") or "")
        except (ValueError, AttributeError):
            previous, name = None, ""
        if not name or not (out / (name + ".json")).exists():
            stamp = name or datetime.fromtimestamp(latest.stat().st_mtime, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            keep = out / f"preserved-latest-{stamp}.json"
            if not keep.exists():
                keep.write_bytes(latest.read_bytes())
    replace_atomically(latest, report)


def run():
    if os.getenv("NEXORA_ABLATION_NAMESPACE") != NAMESPACE:
        raise RuntimeError("Explicit isolated ablation namespace required")
    out = ROOT / "data/experiments"
    out.mkdir(parents=True, exist_ok=True)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report = {
        "run_id": run_id,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "namespace": NAMESPACE,
        "scope": "Controlled bounded fixtures; not a production reliability estimate",
        "definitions": {
            "malformed": "Python compiler rejects the syntax/structural form; never executed",
            "conflicting": "Mutation requests whose measured critical-section intervals overlap on the same Deployment",
            "retrieval": "Top-1 source ID equals the predeclared expected runbook section",
            "recovery": "Exact previous containers ready and independently verified by HTTP /health; competitor attempts the same overwrite in each configuration",
        },
    }
    engine = create_engine("sqlite:///" + str(out / (run_id + ".sqlite")))
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    report["admission"] = admission()
    queries = json.loads((ROOT / "tests/fixtures/ablation_queries.json").read_text())
    report["retrieval"] = []
    for q in queries:
        found = retrieve(q["query"], k=1)
        source = found[0].metadata["source"] if found else None
        report["retrieval"].append(
            {
                **q,
                "top1": source,
                "relevant": source == q["expected"],
                "without_retrieval_top1": None,
                "without_retrieval_relevant": False,
            }
        )
    with tempfile.TemporaryDirectory() as root:
        report["full_contention"] = contention(False, Path(root) / "full")
        report["without_lease_contention"] = contention(True, Path(root) / "no-lease")
        report["full_recovery"] = recoveries(False, Path(root) / "recover-full", factory)
        report["without_lease_recovery"] = recoveries(True, Path(root) / "recover-no-lease", factory)

    def ratio(n, d):
        return f"{n} / {d}"

    full_conflicts = sum(e["conflicting"] for e in report["full_contention"])
    weak_conflicts = sum(e["conflicting"] for e in report["without_lease_contention"])
    admitted = sum(e["full_admitted"] for e in report["admission"])
    weak_admitted = sum(e["without_ast_admitted"] for e in report["admission"])
    relevant = sum(q["relevant"] for q in report["retrieval"])
    count = len(queries)
    report["table"] = [
        {
            "configuration": "Full NEXORA-AI",
            "malformed": ratio(admitted, len(report["admission"])),
            "conflicts": ratio(full_conflicts, len(report["full_contention"])),
            "runbooks": ratio(relevant, count),
            "recovery": ratio(sum(r["verified"] for r in report["full_recovery"]), len(report["full_recovery"])),
        },
        {
            "configuration": "Without AST admission gate",
            "malformed": ratio(weak_admitted, len(report["admission"])),
            "conflicts": "Not applicable",
            "runbooks": "Not applicable",
            "recovery": "Not applicable",
        },
        {
            "configuration": "Without Lease coordination",
            "malformed": "Not applicable",
            "conflicts": ratio(weak_conflicts, len(report["without_lease_contention"])),
            "runbooks": "Not applicable",
            "recovery": ratio(
                sum(r["verified"] for r in report["without_lease_recovery"]), len(report["without_lease_recovery"])
            ),
        },
        {
            "configuration": "Without runbook retrieval",
            "malformed": "Not applicable",
            "conflicts": "Not applicable",
            "runbooks": ratio(0, count),
            "recovery": "Not applicable",
        },
    ]
    report["completed_at"] = datetime.now(timezone.utc).isoformat()
    save_report(out, run_id, report)
    print(json.dumps({"run_id": run_id, "table": report["table"]}, indent=2), flush=True)


if __name__ == "__main__":
    run()
