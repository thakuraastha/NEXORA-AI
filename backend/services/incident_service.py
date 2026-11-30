"""Incident memory: remember failures, root causes, fixes and verified outcomes; recall similar ones.

SQLite (the incidents table) is the record of truth. A separate Chroma collection indexes each
incident's failure signal and diagnosis so a new failure retrieves the most similar past incidents,
with what was tried and whether it worked. The runbook collection is never modified here.
"""
import hashlib
import logging
import re
from functools import lru_cache

from sqlalchemy import select

from backend.models.tables import Incident

VALIDATION_STATES = {"not_run", "passed", "failed"}
DEPLOYMENT_STATES = {"not_deployed", "awaiting_approval", "deployed", "rolled_back", "rejected"}
# Cosine relevance (0..1) below which a past incident is not "similar"; tuned on the chaos lab set.
MIN_RELEVANCE = 0.55
VOLATILE = re.compile(
    # hex addresses, long hashes, timestamps, numbers with units, and pod/ReplicaSet name suffixes
    # (a 4-10 character segment containing a digit, e.g. app-7d9f4c-x2k9p).
    r"0x[0-9a-f]+|\b[0-9a-f]{12,}\b|\b\d{4}-\d{2}-\d{2}[T ][\d:.]+Z?\b|\b\d+(\.\d+)?(ms|s|Mi|Gi|%)?\b"
    r"|-(?=[a-z]*\d)[a-z0-9]{4,10}\b",
    re.I,
)


def signature(signal):
    """A stable fingerprint of the failure: ids, hashes, timestamps and numbers are masked."""
    normalized = VOLATILE.sub("#", signal.lower())
    return hashlib.sha256(" ".join(normalized.split()).encode()).hexdigest()


@lru_cache
def store():
    from langchain_chroma import Chroma

    from backend.core.config import settings
    from rag.embeddings import embeddings
    from rag.retriever import collection_name

    return Chroma(collection_name=collection_name() + "_incidents", embedding_function=embeddings(),
                  persist_directory=settings().chroma_path, collection_metadata={"hnsw:space": "cosine"})


def document(row):
    fix = row.fix_json or {}
    return "\n".join(filter(None, [
        row.signal,
        "Diagnosis: " + row.summary,
        "Root cause: " + row.root_cause if row.root_cause else "",
        "Fix: " + fix.get("explanation", "") if fix.get("explanation") else "",
    ]))


def index(row):
    """Upsert the incident into the vector index. Failure to index never loses the SQL record."""
    try:
        from langchain_core.documents import Document

        store().add_documents([Document(page_content=document(row), metadata={"incident_id": row.id})],
                              ids=[f"incident-{row.id}"])
    except Exception as exc:
        logging.getLogger("nexora.incidents").warning("Incident %s not indexed: %s", row.id, type(exc).__name__)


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


def outcome(row):
    if row.deployment_status == "deployed" and row.validation_status == "passed":
        return "resolved: validated fix deployed"
    if row.deployment_status == "rolled_back":
        return "fix deployed then rolled back"
    if row.validation_status == "failed":
        return "proposed fix failed isolated validation"
    if row.validation_status == "passed":
        return "fix passed isolated validation, not yet deployed"
    return "unresolved"


def summary(row, relevance=None):
    return {"incident_id": row.id, "source": row.source, "summary": row.summary, "root_cause": row.root_cause,
            "fix": (row.fix_json or {}).get("explanation", ""), "fix_file": (row.fix_json or {}).get("file_path", ""),
            "outcome": outcome(row), "occurrences": row.occurrences, "resolution": row.resolution,
            # Only a fix that passed isolated validation and was deployed and verified is trusted knowledge.
            "trusted": row.validation_status == "passed" and row.deployment_status == "deployed",
            "seen_at": row.updated_at.isoformat() if row.updated_at else None,
            **({"relevance": round(relevance, 3)} if relevance is not None else {})}


def similar(db, signal, k=3, exclude=None):
    """Past incidents most similar to this failure signal, best first; empty when memory is empty."""
    try:
        # An empty index simply returns no hits; no private store internals are inspected.
        hits = store().similarity_search_with_relevance_scores(signal, k=k + 1)
    except Exception as exc:
        logging.getLogger("nexora.incidents").warning("Incident recall unavailable: %s", type(exc).__name__)
        return []
    found = []
    for doc, relevance in hits:
        row = db.get(Incident, doc.metadata.get("incident_id"))
        if row is None or row.id == exclude or relevance < MIN_RELEVANCE:
            continue
        found.append(summary(row, relevance))
    return found[:k]


def diagnose_with_memory(db, log, diagnose_fn, project_id=None, source="diagnosis", call=lambda fn: fn()):
    """Diagnose a failure with recall of similar past incidents, then remember it.

    Returns (diagnosis row, incident, diagnosis). call wraps the AI invocation (the API maps
    model/retrieval outages to 503 through it).
    """
    from backend.core.security import redact
    from backend.models.tables import Diagnosis
    from backend.services.rag_service import retrieval_query

    signal = retrieval_query(redact(log))
    past = similar(db, signal)
    result = call(lambda: diagnose_fn(log, past))
    row = Diagnosis(project_id=project_id, error_summary=result["summary"], evidence_json=result)
    db.add(row)
    db.flush()
    incident = record(db, signal=signal, diagnosis=result, source=source, project_id=project_id, diagnosis_id=row.id)
    return row, incident, result
