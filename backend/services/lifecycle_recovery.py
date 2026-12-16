"""Recovery sweeps for work a backend restart (or a dead thread) left half-done. Nothing is ever re-applied.

- Self-healing runs stuck in diagnosing or validating past HEALING_STUCK_SECONDS become ``recoverable`` (nothing was
  changed in the cluster; a new detection opens a fresh run). A run stuck ``approved`` becomes ``needs_human``: the
  backend stopped between approval and the recorded outcome, so whether the template was applied is unknown and an
  operator must inspect the Deployment. It is never applied automatically.
- Release requests still ``releasing`` when the backend starts become ``recoverable`` (with the generation job they
  were releasing): the backend runs as one process, so no request thread survived the restart. The release is not
  repeated; a replay of its Idempotency-Key answers 409 and names the state.

Generation jobs are swept by the generation worker (job_service) and validation runs by the validation worker.
"""
import logging
from datetime import timedelta

from sqlalchemy import select

from backend.models.tables import GenerationJob, HealingRun, ReleaseRequest, now
from backend.services import transitions

LOG = logging.getLogger("nexora.recovery")
ACTOR = "system:lifecycle-recovery"
# Longer than any phase takes when it is alive: diagnosis (model timeout 300 s plus evidence), isolated validation
# (healing_validation_seconds 150 plus cleanup) and an approved redeploy (180 s rollout, 60 s verification, revert).
HEALING_STUCK_SECONDS = 900


def sweep_healing(db, bound=None):
    bound = HEALING_STUCK_SECONDS if bound is None else bound
    cutoff = now() - timedelta(seconds=bound)
    moved = []
    stuck = select(HealingRun).where(HealingRun.status.in_(["diagnosing", "validating", "approved"]))
    for run in list(db.scalars(stuck)):
        updated = run.updated_at if run.updated_at.tzinfo else run.updated_at.replace(tzinfo=cutoff.tzinfo)
        if updated > cutoff:
            continue
        if run.status == "approved":
            target, message = "needs_human", (
                f"Approved, but no outcome was recorded within {bound} s (backend restart or a stopped request): "
                "whether the template was applied is unknown. Inspect the Deployment; NEXORA will not apply it "
                "automatically.")
        else:
            target, message = "recoverable", (
                f"No progress for {bound} s while {run.status} (backend restart or a stopped worker); nothing was "
                "applied to the cluster. A new detection opens a fresh run.")
        try:
            transitions.change(db, run, target, actor=ACTOR, expected=run.status, reason=message, message=message,
                               resolved_at=now())
            moved.append((run.id, target))
        except transitions.TransitionConflict:
            continue  # it moved on by itself meanwhile; nothing was written for it
    db.commit()
    return moved


def sweep_releases(db):
    moved = []
    for request in list(db.scalars(select(ReleaseRequest).where(ReleaseRequest.status == "releasing")
                              .execution_options(all_workspaces=True))):
        message = ("Backend restarted during this release; its outcome was not recorded and it is not repeated. "
                   "Inspect the deployment and its history, then release again with a new Idempotency-Key.")
        transitions.change(db, request, "recoverable", actor=ACTOR, reason=message, message=message)
        if request.generation_job_id:
            job = db.get(GenerationJob, request.generation_job_id, execution_options={"all_workspaces": True})
            if job is not None and job.status == "releasing":
                transitions.change(db, job, "recoverable", actor=ACTOR, reason=message, message=message)
        moved.append(request.id)
    db.commit()
    return moved


def sweep(factory, startup=False):
    """Periodic sweep (validation worker loop); startup=True also recovers interrupted releases."""
    with factory() as db:
        healing = sweep_healing(db)
        releases = sweep_releases(db) if startup else []
    if healing or releases:
        LOG.warning("Lifecycle recovery: healing runs %s, release requests %s", healing, releases)
    return {"healing_runs": healing, "release_requests": releases}
