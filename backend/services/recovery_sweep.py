"""Interrupted operations and journaled outcomes, swept at backend startup and periodically.

A process that dies in the middle of a recovery (SIGKILL, node loss, OOM) leaves its ``rollback_events`` row in
``attempting`` forever. The sweep finds rows that have been attempting for longer than
``interrupted_after_seconds``, skips any whose Deployment is still locked by a live operation Lease, reads the
live Deployment, and marks the row ``interrupted`` with what is actually running. It never writes to the cluster
and never redeploys: an interrupted recovery is reported for an operator to judge, not retried.

Before that, outcomes the database refused at the time (outcome_journal) are written.
"""
import logging
import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update

from backend.core.config import settings
from backend.models.tables import Deployment, RollbackEvent
from backend.services import fencing, outcome_journal

LOG = logging.getLogger("nexora.recovery_sweep")


def default_cluster(environment):
    from backend.services.kubernetes_service import KubernetesService

    return KubernetesService(environment=environment)


def observe(cluster, name):
    """(in_progress, description of what runs now) for Deployment `name`; never raises."""
    holder = None
    try:
        holder = cluster.operation_holder()
    except Exception:
        holder = None  # a read-only identity may not read the Lease; the age bound still applies
    if holder and holder.get("live") and str(holder.get("holder", "")).endswith(":" + name):
        return True, ""
    try:
        live = cluster.raw(name)
    except Exception as exc:
        return False, f"the Deployment could not be read ({type(exc).__name__})"
    metadata, spec, status = live.get("metadata") or {}, live.get("spec") or {}, live.get("status") or {}
    images = ", ".join(c.get("image", "") for c in ((spec.get("template") or {}).get("spec") or {}).get("containers") or [])
    revision = (metadata.get("annotations") or {}).get("deployment.kubernetes.io/revision", "?")
    return False, (f"running now: {images or 'no containers'} (revision {revision}, generation "
                   f"{metadata.get('generation', '?')}, {status.get('readyReplicas', 0)}/{spec.get('replicas', 1)} "
                   f"ready, fence {fencing.token_of(live)})")


def sweep(db, cluster_for=None, now=None, bound_seconds=None):
    """One pass. Returns {"replayed": n, "interrupted": [rollback event ids]}."""
    replayed = outcome_journal.replay(db)
    bound = bound_seconds if bound_seconds is not None else settings().interrupted_after_seconds
    moment = now or datetime.now(timezone.utc)
    cutoff = (moment - timedelta(seconds=bound)).replace(tzinfo=None)  # stored timestamps are naive UTC
    cluster_for = cluster_for or default_cluster
    clusters, marked = {}, []
    stuck = list(db.scalars(select(RollbackEvent).where(RollbackEvent.status == fencing.ATTEMPTING,
                                                        RollbackEvent.created_at < cutoff)))
    for event in stuck:
        row = db.get(Deployment, event.deployment_id) if event.deployment_id else None
        env = row.environment if row is not None and row.environment in ("staging", "production") else "production"
        try:
            cluster = clusters.get(env) or clusters.setdefault(env, cluster_for(env))
        except Exception as exc:
            cluster, observed = None, f"the cluster could not be reached ({type(exc).__name__})"
        if cluster is not None:
            busy, observed = observe(cluster, event.deployment_name)
            if busy:
                continue
        reason = (f"{event.reason}; {fencing.INTERRUPTED}: the operation stopped before recording an outcome; "
                  f"{observed}; nothing was redeployed")[:2000]
        # Conditional on the row still attempting: a late finish or another sweeper wins, never both.
        done = db.execute(update(RollbackEvent).where(RollbackEvent.id == event.id,
                                                      RollbackEvent.status == fencing.ATTEMPTING)
                          .values(status=fencing.INTERRUPTED, reason=reason))
        if done.rowcount:
            marked.append(event.id)
    db.commit()
    if marked or replayed:
        LOG.warning("Recovery sweep: %s journaled outcomes recorded, rollbacks marked interrupted: %s", replayed, marked)
    return {"replayed": replayed, "interrupted": marked}


def run_forever(factory=None, interval=None, stop=None):
    """Startup pass, then one pass every `recovery_sweep_seconds`. Never raises."""
    from backend.core.database import SessionLocal

    stop = stop or threading.Event()
    while True:
        try:
            with (factory or SessionLocal)() as db:
                sweep(db)
        except Exception as exc:
            LOG.warning("Recovery sweep failed: %s", type(exc).__name__)
        if stop.wait(interval or settings().recovery_sweep_seconds):
            return


def start():
    threading.Thread(target=run_forever, daemon=True, name="nexora-recovery-sweep").start()

