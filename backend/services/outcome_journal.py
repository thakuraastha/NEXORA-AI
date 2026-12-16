"""Durable fallback for release and recovery outcomes the database could not take.

An application release whose outcome cannot be written to the database (the database is down or locked) must
neither be rolled back for that reason nor be forgotten. The outcome is appended to a JSON-lines journal on the
data volume (fsync'd) and written to the database later by ``replay``, which the recovery sweep runs at startup
and periodically. Each entry carries an operation key that is also stored as an ``OperationReceipt`` in the same
transaction as the row it describes, so a replay (or a retry after an ambiguous commit) never records an outcome
twice.

Entry kinds:
  deployment       a ``deployments`` row (release, failed release or recovered release)
  rollback_event   the final status of a ``rollback_events`` row (``id`` when the row exists, else a new row)
"""
import fcntl
import json
import os
from datetime import datetime, timezone
from pathlib import Path

LIMIT = 500


def path():
    from backend.core.config import ROOT

    return Path(os.environ.get("NEXORA_OUTCOME_JOURNAL") or ROOT / "data" / "release-outcomes.jsonl")


def _locked(journal):
    journal.parent.mkdir(parents=True, exist_ok=True)
    lock = (journal.parent / (journal.name + ".lock")).open("a")
    fcntl.flock(lock, fcntl.LOCK_EX)
    return lock


def append(entry):
    """Append one outcome; returns the stored entry. Raises OSError if even the journal cannot be written."""
    journal = path()
    stored = {**entry, "journaled_at": datetime.now(timezone.utc).isoformat(), "replayed": False}
    lock = _locked(journal)
    try:
        with journal.open("a") as stream:
            stream.write(json.dumps(stored, default=str) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        lock.close()
    return stored


def entries():
    journal = path()
    if not journal.exists():
        return []
    found = []
    for line in journal.read_text().splitlines():
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            found.append(value)
    return found


def pending():
    return [e for e in entries() if not e.get("replayed")]


def _rewrite(journal, items):
    temp = journal.parent / (journal.name + ".tmp")
    temp.write_text("".join(json.dumps(e, default=str) + "\n" for e in items[-LIMIT:]))
    os.replace(temp, journal)


def replay(db):
    """Write every pending entry to the database; returns the number written. Entries stay pending while the
    database still refuses them."""
    from backend.models.tables import OperationReceipt

    journal = path()
    if not journal.exists():
        return 0
    lock = _locked(journal)
    try:
        items = entries()
        written = 0
        for entry in items:
            if entry.get("replayed"):
                continue
            key = entry.get("key")
            try:
                if key and db.get(OperationReceipt, key) is not None:
                    entry["replayed"] = True  # already recorded (the original commit did land)
                    continue
                _apply(db, entry)
                db.commit()
                entry["replayed"] = True
                written += 1
            except Exception:
                db.rollback()
        _rewrite(journal, items)
        return written
    finally:
        lock.close()


def _apply(db, entry):
    from backend.models.tables import Deployment, OperationReceipt, RollbackEvent

    if entry.get("kind") == "deployment":
        fields = dict(entry["row"])
        if fields.get("deployed_at"):
            fields["deployed_at"] = datetime.fromisoformat(fields["deployed_at"]).replace(tzinfo=None)
        row = Deployment(**fields)
        db.add(row)
        db.flush()
        for receipt_id, result in (entry.get("receipts") or {}).items():
            db.merge(OperationReceipt(id=receipt_id.replace("{id}", str(row.id)), result=result))
        if entry.get("key"):
            db.merge(OperationReceipt(id=entry["key"], result={"deployment_id": row.id, "replayed": True}))
    elif entry.get("kind") == "rollback_event":
        fields = dict(entry["event"])
        event = db.get(RollbackEvent, entry["id"]) if entry.get("id") else None
        if event is None:
            event = RollbackEvent(**{k: v for k, v in fields.items() if k != "id"})
            db.add(event)
        else:
            for name, value in fields.items():
                setattr(event, name, value)
        if entry.get("key"):
            db.merge(OperationReceipt(id=entry["key"], result={"rollback_event": True, "replayed": True}))
    else:
        raise ValueError("unknown journal entry kind")
