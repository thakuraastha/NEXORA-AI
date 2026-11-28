"""Persistent scan orchestration; graph results are rebuilt even when file parsing is cached."""

import json
import time
import fnmatch
from concurrent.futures import ThreadPoolExecutor
from sqlalchemy import select, update
from sqlalchemy.orm import sessionmaker
from backend.models.tables import DeadScan, DeadFinding, DeadOccurrence, DeadReviewEvent, Project, now
from .ingestion import inputs
from .analyzer import analyze_sources, digest

EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nexora-static-scan")


class Cancelled(Exception):
    pass


def recover_scans(factory):
    with factory() as db:
        for scan in db.scalars(select(DeadScan).where(DeadScan.status.in_(["queued", "running"]))):
            scan.status = "interrupted"
            scan.error = "Backend restarted; create a new scan. Partial history is retained."
            scan.completed_at = now()
        db.commit()


def _run_scan(identifier, factory):
    started = time.monotonic()
    with factory() as db:
        scan = db.get(DeadScan, identifier)
        if scan.status == "cancelled":
            return
        scan.status = "running"
        db.commit()
        config = scan.configuration
        project = db.get(Project, config["project_id"]) if config["mode"] == "project" else None
        project_files = dict(project.files) if project else None
        source_key = scan.source_key

    def progress(done, total, path):
        with factory() as db:
            scan = db.get(DeadScan, identifier)
            if scan.status == "cancelled":
                raise Cancelled()
            scan.progress = {"analyzed": done, "total": total, "current_file": path}
            db.commit()

    try:
        github_service = None
        if config["mode"] == "github" and config.get("connection_id"):
            from backend.services.github_connections import service

            with factory() as db:
                github_service = service(db, config["connection_id"])
        ingestion = time.monotonic()
        with inputs(config, project_files, github_service=github_service) as (files, provenance):
            # Saved projects include support files; only Python files enter this adapter.
            from .ingestion import EXCLUDE

            skipped = list(provenance.get("skipped", []))
            sources = {}
            for path, source in files.items():
                if not path.endswith(".py"):
                    continue
                if (
                    any(part in EXCLUDE for part in path.split("/")[:-1])
                    or path.endswith(("_pb2.py", "_pb2_grpc.py"))
                    or any(fnmatch.fnmatch(path, pattern) for pattern in config["ignore"])
                ):
                    skipped.append({"file": path, "reason": "configured or standard exclusion"})
                else:
                    sources[path] = source
            provenance = {**provenance, "skipped": skipped}
            if not config["include_tests"]:
                sources = {
                    path: source
                    for path, source in sources.items()
                    if not path.split("/")[-1].startswith("test_") and "tests" not in path.split("/")
                }
            if not sources:
                raise ValueError("No supported Python files remain in this scan scope")
            result = analyze_sources(
                sources, config["entry_points"], config["public_api"], config["include_tests"], progress
            )
            result["timing"]["ingestion_seconds"] = time.monotonic() - ingestion - result["timing"]["total_seconds"]
            result["timing"]["wall_seconds"] = time.monotonic() - started
            status = (
                "partial"
                if result["failed_files"]
                or any(
                    item["reason"]
                    in {"scan size limit", "unreadable UTF-8 source", "unsupported language", "symlink or escaped path"}
                    for item in provenance.get("skipped", [])
                )
                else "completed"
            )
            with factory() as db:
                scan = db.get(DeadScan, identifier)
                claimed = db.execute(
                    update(DeadScan)
                    .where(DeadScan.id == identifier, DeadScan.status == "running")
                    .values(status="saving")
                )
                if claimed.rowcount != 1:
                    db.rollback()
                    raise Cancelled()
                scan.sources = sources
                scan.provenance = {
                    **provenance,
                    "analyzed_paths": result["parsed_files"],
                    "source_fingerprint": digest(json.dumps(sources, sort_keys=True)),
                }
                scan.analysis = {key: value for key, value in result.items() if key != "findings"}
                detected = set()
                if any(item["reason"] == "unsupported language" for item in provenance.get("skipped", [])):
                    for item in result["findings"]:
                        item["confidence"] = "low"
                        item["classification"] = "dynamic_or_uncertain"
                        item["limitations"].append("Unsupported-language callers and FFI boundaries are not modeled")
                for finding in result["findings"]:
                    identity = finding["symbol"]["identity"]
                    key = digest(source_key + "|" + identity)
                    detected.add(key)
                    record = db.get(DeadFinding, key)
                    if record is None:
                        record = DeadFinding(id=key, source_key=source_key, symbol_identity=identity)
                        db.add(record)
                    elif record.status == "resolved":
                        record.status = "open"
                        record.resolution = ""
                        db.add(
                            DeadReviewEvent(
                                finding_id=key,
                                actor="analyzer",
                                status="open",
                                reason="Candidate detected again in a later scan",
                            )
                        )
                    record.last_seen = now()
                    db.add(
                        DeadOccurrence(id=identifier + ":" + key, scan_id=identifier, finding_id=key, evidence=finding)
                    )
                # Resolve only absence of the exact symbol, not a change in confidence/callers.
                # Deleted or moved files are deliberately not sufficient evidence of removal.
                present = {node["identity"] for node in result["nodes"]}
                if status == "completed":
                    for record in db.scalars(select(DeadFinding).where(DeadFinding.source_key == source_key)):
                        if record.id in detected or record.status in {"resolved", "false_positive", "suppressed"}:
                            continue
                        previous = db.scalar(
                            select(DeadOccurrence)
                            .join(DeadScan, DeadScan.id == DeadOccurrence.scan_id)
                            .where(DeadOccurrence.finding_id == record.id)
                            .order_by(DeadScan.created_at.desc())
                        )
                        if not previous:
                            continue
                        symbol = previous.evidence["symbol"]
                        if symbol["file"] in result["parsed_files"] and record.symbol_identity not in present:
                            # Rename/move matching is intentionally conservative: no auto-resolution
                            # when an equivalent body survives with a different qualified identity.
                            similar = any(
                                node.get("body_fingerprint")
                                and node.get("body_fingerprint") == symbol.get("body_fingerprint")
                                for node in result["nodes"]
                            )
                            if similar:
                                continue
                            record.status = "resolved"
                            record.resolution = "verified_by_scan:" + identifier
                            db.add(
                                DeadReviewEvent(
                                    finding_id=record.id,
                                    actor="analyzer",
                                    status="resolved",
                                    reason="Exact symbol absent from a successfully parsed file in the same scan scope",
                                )
                            )
                scan.status = status
                scan.completed_at = now()
                scan.progress = {
                    "analyzed": len(result["parsed_files"]),
                    "total": len(sources),
                    "failed": len(result["failed_files"]),
                }
                db.commit()
    except Cancelled:
        return
    except Exception as exc:
        with factory() as db:
            scan = db.get(DeadScan, identifier)
            if scan.status != "cancelled":
                scan.status = "failed"
                scan.error = (
                    str(exc)[:500]
                    if isinstance(exc, ValueError)
                    else "Scan failed; inspect source availability, permissions and parser limits"
                )
                scan.completed_at = now()
                db.commit()


def run_scan(identifier, factory):
    try:
        _run_scan(identifier, factory)
    except Exception:
        with factory() as db:
            scan = db.get(DeadScan, identifier)
            if scan and scan.status not in {"cancelled", "completed", "partial"}:
                scan.status = "failed"
                scan.error = "Scan setup failed; verify the project, source configuration and database"
                scan.completed_at = now()
                db.commit()


def schedule(identifier, db):
    factory = sessionmaker(bind=db.get_bind(), expire_on_commit=False)
    EXECUTOR.submit(run_scan, identifier, factory)
