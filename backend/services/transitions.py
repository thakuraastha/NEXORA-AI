"""State changes with history: one compare-and-set UPDATE plus one append-only StateTransition row.

``change`` reads the entity's current state, refuses a move the entity's state machine does not allow
(IllegalTransition), then updates the row only if it is still in that state (compare-and-set) and appends the
transition in the same session. Nothing is committed here: the caller commits the change together with the work
it records, so a crash or a failed commit leaves neither the new state nor its history row.

actor is the requesting user's identity, or ``system:<component>`` when a background component (the generation
worker, the validation worker, the watchdog, self-healing, startup recovery) made the change.

Legal transitions per entity type (``""`` is creation):
"""
from sqlalchemy import select, update

from backend.models.tables import GenerationJob, HealingRun, ReleaseRequest, StateTransition, ValidationRun, now

# Generation jobs. "saving" and "interrupted" are the pre-0013 names of validating and recoverable: rows written by
# an older backend keep working (migration 0013 renames interrupted rows; a live saving row is swept at startup).
GENERATION_JOB = {
    "": {"queued"},
    "queued": {"running", "cancelled", "failed"},
    "running": {"validating", "failed", "cancelled", "recoverable"},
    "validating": {"awaiting_approval", "review_blocked", "failed", "cancelled", "recoverable"},
    "saving": {"awaiting_approval", "review_blocked", "failed", "cancelled", "recoverable"},
    # A saved project waits for an operator's source approval and a release; approval itself is an ApprovalRecord.
    "awaiting_approval": {"releasing"},
    "review_blocked": {"releasing"},  # the source was fixed and approved after the blocked generation
    "releasing": {"completed", "awaiting_approval", "recoverable"},
    # recoverable: stopped by a restart. Without a project the user may requeue it (bounded); with a project it
    # was interrupted while releasing and may be released again.
    "recoverable": {"queued", "releasing"},
    "interrupted": {"queued"},
    "completed": set(), "failed": set(), "cancelled": set(),
}

VALIDATION_RUN = {
    "": {"queued"},
    "queued": {"running", "failed"},
    "running": {"passed", "failed", "unavailable", "recoverable"},
    "recoverable": {"queued"},  # requeued once after a restart; a second interruption stays recoverable
    "passed": set(), "failed": set(), "unavailable": set(),
}

HEALING_RUN = {
    "": {"detected"},
    "detected": {"diagnosing", "skipped_baseline", "superseded", "failed", "recoverable"},
    "diagnosing": {"cleared", "needs_human", "validating", "failed", "superseded", "recoverable"},
    "validating": {"awaiting_approval", "validation_failed", "failed", "superseded", "recoverable"},
    "awaiting_approval": {"approved", "rejected", "superseded"},
    # approved -> needs_human: the backend stopped before the outcome was recorded; never applied automatically.
    "approved": {"stale", "redeploy_failed", "healed", "needs_human", "superseded"},
    "validation_failed": {"rejected"},
    "needs_human": {"rejected"},
}

RELEASE_REQUEST = {
    "": {"releasing"},
    "releasing": {"completed", "failed", "recoverable"},
    "completed": set(), "failed": set(), "recoverable": set(),
}

MACHINES = {
    GenerationJob: ("generation_job", GENERATION_JOB),
    ValidationRun: ("validation_run", VALIDATION_RUN),
    HealingRun: ("healing_run", HEALING_RUN),
    ReleaseRequest: ("release_request", RELEASE_REQUEST),
}


class IllegalTransition(RuntimeError):
    """The state machine does not allow this move."""


class TransitionConflict(RuntimeError):
    """The entity was not in the expected state (another actor changed it first); nothing was written."""

    def __init__(self, message, current=None):
        super().__init__(message)
        self.current = current


def legal(model, from_state, to_state):
    return to_state in MACHINES[model][1].get(from_state or "", set())


def _record(db, entity_type, entity_id, from_state, to_state, actor, reason):
    if not actor:
        raise ValueError("A state transition needs an actor (a user identity or system:<component>)")
    db.add(StateTransition(entity_type=entity_type, entity_id=str(entity_id), from_state=from_state or "",
                           to_state=to_state, actor=str(actor)[:100], reason=(reason or "")[:2000]))


def created(db, entity, *, actor, reason=""):
    """Record the creation of a new entity (flushes it first, so its id exists)."""
    entity_type, machine = MACHINES[type(entity)]
    if entity.status is None:
        entity.status = sorted(machine[""])[0]
    if entity.status not in machine[""]:
        raise IllegalTransition(f"A {entity_type} cannot start in state {entity.status}")
    db.flush()
    _record(db, entity_type, entity.id, "", entity.status, actor, reason)
    db.flush()


def change(db, entity, to_state, *, actor, reason="", expected=None, where=(), **values):
    """Move ``entity`` (an ORM instance) to ``to_state``; returns the state it left.

    expected: the state(s) the caller requires the entity to be in (TransitionConflict otherwise).
    where: extra compare-and-set conditions (SQL expressions) on the row.
    values: other columns written in the same UPDATE."""
    if not actor:
        raise ValueError("A state transition needs an actor (a user identity or system:<component>)")
    model = type(entity)
    entity_type, _ = MACHINES[model]
    current = db.execute(select(model.status).where(model.id == entity.id)
                         .execution_options(all_workspaces=True)).scalar_one_or_none()
    if current is None:
        raise TransitionConflict(f"{entity_type} {entity.id} does not exist")
    if expected is not None and current not in ({expected} if isinstance(expected, str) else set(expected)):
        raise TransitionConflict(f"{entity_type} {entity.id} is {current}, not {expected}", current)
    if not legal(model, current, to_state):
        raise IllegalTransition(f"{entity_type} {entity.id} cannot move from {current} to {to_state}")
    if hasattr(model, "updated_at") and "updated_at" not in values and model is not HealingRun:
        values["updated_at"] = now()
    won = db.execute(update(model).where(model.id == entity.id, model.status == current, *where)
                     .values(status=to_state, **values)
                     .execution_options(synchronize_session="fetch")).rowcount
    if won != 1:
        raise TransitionConflict(f"{entity_type} {entity.id} changed while moving it to {to_state}")
    _record(db, entity_type, entity.id, current, to_state, actor, reason)
    db.flush()
    return current


def history(db, entity_type, entity_id):
    return list(db.scalars(select(StateTransition).where(StateTransition.entity_type == entity_type,
                                                         StateTransition.entity_id == str(entity_id))
                           .order_by(StateTransition.id)))


def view(row):
    return {"from": row.from_state or None, "to": row.to_state, "actor": row.actor, "reason": row.reason,
            "at": row.created_at.isoformat() if row.created_at else None}
