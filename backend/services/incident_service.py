"""Incident memory: remember failures, root causes, fixes and verified outcomes; recall similar ones.

SQLite (the incidents table) is the record of truth. A separate Chroma collection indexes each
incident's failure signal and diagnosis so a new failure retrieves the most similar past incidents,
with what was tried and whether it worked. The runbook collection is never modified here.
"""
import hashlib
import logging
import re
from collections import Counter
from functools import lru_cache

from sqlalchemy import select

from backend.models.tables import Incident

VALIDATION_STATES = {"not_run", "passed", "failed"}
SEVERITIES = {"unknown", "info", "warning", "critical"}
RECORD_FIELDS = {"application", "severity", "severity_reason", "category", "confidence", "commit_sha", "image_digest",
                 "deployment_version", "metrics", "events", "recovery_seconds", "lessons_learned"}
DEPLOYMENT_STATES = {"not_deployed", "awaiting_approval", "deployed", "rolled_back", "rejected", "unverified"}
# Cosine relevance (0..1) below which a past incident is not "similar"; tuned on the chaos lab set.
MIN_RELEVANCE = 0.55
VOLATILE = re.compile(
    # hex addresses, long hashes, timestamps, numbers with units, and pod/ReplicaSet name suffixes
    # (a 4-10 character segment containing a digit, e.g. app-7d9f4c-x2k9p).
    r"0x[0-9a-f]+|\b[0-9a-f]{12,}\b|\b\d{4}-\d{2}-\d{2}[T ][\d:.]+Z?\b|\b\d+(\.\d+)?(ms|s|Mi|Gi|%)?\b"
    r"|-(?=[a-z]*\d)[a-z0-9]{4,10}\b",
    re.I,
)

# Knowledge-base versioning. Every vector document records the knowledge-base version (the document() text format
# and this metadata schema) and the embedding model that produced its vector. Retrieval keeps only hits whose version
# is in COMPATIBLE_KB_VERSIONS and whose embedding model is the configured one; any other hit is skipped and logged,
# never mixed into the answer. SQLite stays the record of truth, so reindex() rebuilds every document at the current
# version from it without losing anything.
# Version 1 is what was written before versioning existed: those documents carry no kb_version key and are read as
# version 1 explicitly (kb_version()). Their text is exactly what document() produces today and their vectors came
# from the collection's own model (collection_name() is model-specific), so version 1 stays compatible.
# When document() or the embedding changes in a way that alters vectors: bump KB_VERSION, remove the old versions
# from COMPATIBLE_KB_VERSIONS, then run reindex() (POST /api/incidents/memory/reindex). GET
# /api/incidents/memory/version shows which versions the collection holds.
# Chroma cannot match a missing metadata key, so the version check runs on the returned hits rather than as a where
# filter (a filter would hide every legacy document).
LEGACY_KB_VERSION = 1
KB_VERSION = 2
COMPATIBLE_KB_VERSIONS = frozenset({LEGACY_KB_VERSION, KB_VERSION})


def signature(signal):
    """A stable fingerprint of the failure: ids, hashes, timestamps and numbers are masked."""
    normalized = VOLATILE.sub("#", signal.lower())
    return hashlib.sha256(" ".join(normalized.split()).encode()).hexdigest()


def store():
    from rag.retriever import CHROMA_OPEN  # one shared client registry: never opened concurrently

    with CHROMA_OPEN:
        return open_store()


@lru_cache
def open_store():
    from langchain_chroma import Chroma

    from backend.core.config import settings
    from rag.embeddings import embeddings

    return Chroma(collection_name=store_name(), embedding_function=embeddings(),
                  persist_directory=settings().chroma_path, collection_metadata={"hnsw:space": "cosine"})


def store_name():
    from rag.retriever import collection_name

    return collection_name() + "_incidents"


def document(row):
    fix = row.fix_json or {}
    return "\n".join(filter(None, [
        f"Category: {row.category}" if row.category and row.category != "unknown" else "",
        row.signal,
        "Diagnosis: " + row.summary,
        "Root cause: " + row.root_cause if row.root_cause else "",
        "Fix: " + fix.get("explanation", "") if fix.get("explanation") else "",
    ]))


def trusted(row):
    """Only a fix that passed isolated validation and was deployed and verified is trusted knowledge."""
    return row.validation_status == "passed" and row.deployment_status == "deployed"


def embedding_model():
    from backend.core.config import settings

    return settings().embedding_model


def metadata(row):
    """Filterable vector metadata (Chroma accepts scalars only), stamped with the knowledge-base version."""
    return {"incident_id": row.id, "category": row.category or "unknown", "severity": row.severity or "unknown",
            "application": row.application or "", "source": row.source, "trusted": trusted(row),
            "kb_version": KB_VERSION, "embedding_model": embedding_model()}


def kb_version(meta):
    """The knowledge-base version of a stored document; a document without one is the legacy version, and an
    unreadable one is None (never compatible)."""
    value = (meta or {}).get("kb_version")
    if value is None:
        return LEGACY_KB_VERSION
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def compatible(meta, model=None):
    """True when a stored document may be mixed into results with documents written today. A legacy document has
    no embedding_model key: its vector came from the collection's own model, which is the configured one."""
    meta, model = meta or {}, model or embedding_model()
    return kb_version(meta) in COMPATIBLE_KB_VERSIONS and meta.get("embedding_model", model) == model


def describe(metadatas, model=None):
    """Which knowledge-base versions and embedding models a set of stored documents holds, and whether any of them
    needs reindex() before retrieval will use it."""
    model = model or embedding_model()
    metadatas = [m or {} for m in metadatas]
    stale = sum(not compatible(m, model) for m in metadatas)
    return {"current_kb_version": KB_VERSION, "legacy_kb_version": LEGACY_KB_VERSION,
            "compatible_kb_versions": sorted(COMPATIBLE_KB_VERSIONS), "embedding_model": model,
            "documents": len(metadatas),
            "kb_versions": dict(sorted(Counter(str(kb_version(m)) for m in metadatas).items())),
            "embedding_models": dict(sorted(Counter(m.get("embedding_model", "not recorded (legacy)")
                                                    for m in metadatas).items())),
            "legacy_documents": sum("kb_version" not in m for m in metadatas),
            "incompatible_documents": stale, "reindex_needed": stale > 0}


def versions():
    """describe() for the live incident collection. Read-only."""
    return {"collection": store_name(), **describe(store().get(include=["metadatas"])["metadatas"])}


def index(row):
    """Upsert the incident into the vector index. Failure to index never loses the SQL record."""
    try:
        from langchain_core.documents import Document

        store().add_documents([Document(page_content=document(row), metadata=metadata(row))], ids=[f"incident-{row.id}"])
    except Exception as exc:
        logging.getLogger("nexora.incidents").warning("Incident %s not indexed: %s", row.id, type(exc).__name__)


def reindex(db):
    """Rebuild every incident's vector document from SQLite at the current knowledge-base version. Upserts by
    incident id, so it is idempotent; documents of pruned incidents are not recreated. Returns the count written."""
    from langchain_core.documents import Document

    rows = list(db.scalars(select(Incident).order_by(Incident.id)))
    for start in range(0, len(rows), 100):
        batch = rows[start:start + 100]
        store().add_documents([Document(page_content=document(row), metadata=metadata(row)) for row in batch],
                              ids=[f"incident-{row.id}" for row in batch])
    return len(rows)


def record(db, *, signal, diagnosis, source="diagnosis", project_id=None, diagnosis_id=None):
    """Create an incident, or count a recurrence of an identical failure signature."""
    key = signature(signal)
    causes = diagnosis.get("possible_causes") or []
    same_project = Incident.project_id.is_(None) if project_id is None else Incident.project_id == project_id
    row = db.scalars(select(Incident).where(Incident.signature == key, same_project).order_by(Incident.id.desc())).first()
    if row is not None:
        row.occurrences += 1
        row.diagnosis_id = diagnosis_id or row.diagnosis_id
    else:
        row = Incident(project_id=project_id, diagnosis_id=diagnosis_id, source=source, signature=key,
                       signal=signal[:4000], summary=diagnosis["summary"][:3000],
                       root_cause=(causes[0] if causes else "")[:3000])
        db.add(row)
    db.flush()
    index(row)
    return row


def update(db, row, *, fix=None, validation_status=None, deployment_status=None, resolution=None):
    if validation_status is not None and validation_status not in VALIDATION_STATES:
        raise ValueError(f"validation_status must be one of {sorted(VALIDATION_STATES)}")
    if deployment_status is not None and deployment_status not in DEPLOYMENT_STATES:
        raise ValueError(f"deployment_status must be one of {sorted(DEPLOYMENT_STATES)}")
    if fix is not None:
        row.fix_json = {k: fix[k] for k in ("file_path", "explanation", "diff", "content_hash") if k in fix}
    for name, value in [("validation_status", validation_status), ("deployment_status", deployment_status),
                        ("resolution", resolution)]:
        if value is not None:
            setattr(row, name, value)
    db.flush()
    index(row)
    return row


def enrich(db, row, **fields):
    """Fill the structured record (spec 11). Unknown fields are refused; evidence is bounded and redacted."""
    from backend.core.security import redact

    unknown = set(fields) - RECORD_FIELDS
    if unknown:
        raise ValueError(f"unknown incident fields: {sorted(unknown)}")
    if fields.get("severity") is not None and fields["severity"] not in SEVERITIES:
        raise ValueError(f"severity must be one of {sorted(SEVERITIES)}")
    for name, value in fields.items():
        if value is None:
            continue
        if name == "metrics":
            row.metrics_json = {k: v for k, v in dict(value).items()}
        elif name == "events":
            row.events_json = [{k: redact(str(v))[:300] for k, v in e.items()} for e in list(value)[-10:]]
        elif name in {"lessons_learned", "severity_reason"}:
            setattr(row, name, redact(str(value))[:2000])
        else:
            setattr(row, name, value if name == "recovery_seconds" else str(value)[:300])
    db.flush()
    index(row)
    return row


def category(diagnosis):
    """The failure class: the first specific deterministic signature found, else the first found."""
    from backend.services.rag_service import SIGNATURES

    found = diagnosis.get("signals") or {}
    specific = [name for name, *_rest, is_specific in SIGNATURES if is_specific and name in found]
    generic = [name for name, *_ in SIGNATURES if name in found]
    return (specific or generic or ["unknown"])[0]


def prune(db, now=None, untrusted_days=None, trusted_days=None):
    """Retention: unverified incidents older than untrusted_days and verified ones older than trusted_days
    leave both SQLite and the vector index. Returns the number removed."""
    from datetime import timedelta

    from backend.core.config import settings
    from backend.models.tables import now as utcnow

    cfg, moment = settings(), now or utcnow()
    untrusted_cutoff = moment - timedelta(days=untrusted_days or cfg.incident_retention_untrusted_days)
    trusted_cutoff = moment - timedelta(days=trusted_days or cfg.incident_retention_trusted_days)
    stale = [row for row in db.scalars(select(Incident).where(Incident.updated_at < untrusted_cutoff))
             if not trusted(row) or row.updated_at < trusted_cutoff]
    if not stale:
        return 0
    ids = [f"incident-{row.id}" for row in stale]
    for row in stale:
        db.delete(row)
    db.flush()
    try:
        store().delete(ids=ids)
    except Exception as exc:  # the SQL record is authoritative; a stale vector only resolves to nothing
        logging.getLogger("nexora.incidents").warning("Pruned incidents not removed from the index: %s", type(exc).__name__)
    return len(stale)


def ended(db, ids):
    """{incident id: "healed" | "cleared"} for incidents whose failure has ended: a linked self-healing run
    verified the recovery, or every operational event recorded for the incident has resolved (the signal
    stopped). Neither claims that a fix was validated; that stays the trusted (verified) outcome."""
    from backend.models.tables import HealingRun, OperationalEvent

    ids = [i for i in ids if i is not None]
    if not ids:
        return {}
    result = {}
    events = {}
    for incident_id, status in db.execute(select(OperationalEvent.incident_id, OperationalEvent.status)
                                          .where(OperationalEvent.incident_id.in_(ids))):
        events.setdefault(incident_id, []).append(status)
    for incident_id, statuses in events.items():
        if statuses and all(status == "resolved" for status in statuses):
            result[incident_id] = "cleared"
    for (incident_id,) in db.execute(select(HealingRun.incident_id).where(HealingRun.incident_id.in_(ids),
                                                                         HealingRun.status == "healed")):
        result[incident_id] = "healed"
    return result


def outcome(row, end=None):
    if row.deployment_status == "deployed" and row.validation_status == "passed":
        return "resolved: validated fix deployed"
    if row.deployment_status == "rolled_back":
        return "fix deployed then rolled back"
    if row.deployment_status == "unverified":
        return "fix deployed but not verified; the deployment was changed by another actor"
    if row.validation_status == "failed":
        return "proposed fix failed isolated validation"
    if row.validation_status == "passed":
        return "fix passed isolated validation, not yet deployed"
    if end == "healed":
        return "healed: self-healing verified the recovery"
    if end == "cleared":
        return "cleared: the failure signal stopped"
    return "unresolved"


def summary(row, relevance=None, end=None):
    return {"incident_id": row.id, "source": row.source, "summary": row.summary, "root_cause": row.root_cause,
            "fix": (row.fix_json or {}).get("explanation", ""), "fix_file": (row.fix_json or {}).get("file_path", ""),
            "outcome": outcome(row, end), "occurrences": row.occurrences, "resolution": row.resolution,
            "trusted": trusted(row), "application": row.application, "severity": row.severity,
            "severity_reason": row.severity_reason, "category": row.category, "confidence": row.confidence, "commit_sha": row.commit_sha,
            "image_digest": row.image_digest, "deployment_version": row.deployment_version,
            "recovery_seconds": row.recovery_seconds, "lessons_learned": row.lessons_learned,
            "seen_at": row.updated_at.isoformat() if row.updated_at else None,
            **({"relevance": round(relevance, 3)} if relevance is not None else {})}


def search(vectors, signal, k, where=None, min_relevance=MIN_RELEVANCE):
    """[(metadata, relevance)] of the k nearest stored documents, best first, keeping only documents of a compatible
    knowledge-base version and embedding model and at or above min_relevance. Shared by similar() and the retrieval
    evaluation (scripts/evaluate_incident_retrieval.py), so the evaluation measures this exact path.
    Skipped documents would shrink the answer, so the search widens (up to 8k) until k compatible ones are found."""
    model, fetch = embedding_model(), k
    while True:
        hits = vectors.similarity_search_with_relevance_scores(signal, k=fetch, **({"filter": where} if where else {}))
        kept = [(doc.metadata, relevance) for doc, relevance in hits if compatible(doc.metadata, model)]
        if len(kept) >= k or len(hits) < fetch or fetch >= 8 * k:
            break
        fetch *= 2
    if len(kept) < len(hits):
        logging.getLogger("nexora.incidents").warning(
            "%d incident documents skipped: not knowledge-base version %s with %s; run reindex",
            len(hits) - len(kept), sorted(COMPATIBLE_KB_VERSIONS), model)
    return [(meta, relevance) for meta, relevance in kept[:k] if relevance >= min_relevance]


def similar(db, signal, k=3, exclude=None, where=None):
    """Past incidents most similar to this failure signal, best first; empty when memory is empty.
    where: optional metadata filter, e.g. {"category": "oom_killed"} or {"trusted": True}."""
    try:
        # An empty index simply returns no hits; no private store internals are inspected.
        hits = search(store(), signal, k=k + 1, where=where)
    except Exception as exc:
        logging.getLogger("nexora.incidents").warning("Incident recall unavailable: %s", type(exc).__name__)
        return []
    rows = []
    for meta, relevance in hits:
        row = db.get(Incident, meta.get("incident_id"))
        if row is None or row.id == exclude:
            continue
        rows.append((row, relevance))
    finished = ended(db, [row.id for row, _ in rows])
    return [summary(row, relevance, finished.get(row.id)) for row, relevance in rows][:k]


def diagnose_with_memory(db, log, diagnose_fn, project_id=None, source="diagnosis", call=lambda fn: fn(), recall=True):
    """Diagnose a failure with recall of similar past incidents, then remember it.

    recall=False (research baseline C) skips the memory lookup entirely: nothing is recalled.

    Returns (diagnosis row, incident, diagnosis). call wraps the AI invocation (the API maps
    model/retrieval outages to 503 through it).
    """
    from backend.core.security import redact
    from backend.models.tables import Diagnosis
    from backend.services.rag_service import retrieval_query

    signal = retrieval_query(redact(log))
    past = similar(db, signal) if recall else []
    result = call(lambda: diagnose_fn(log, past))
    row = Diagnosis(project_id=project_id, error_summary=result["summary"], evidence_json=result)
    db.add(row)
    db.flush()
    incident = record(db, signal=signal, diagnosis=result, source=source, project_id=project_id, diagnosis_id=row.id)
    return row, incident, result
