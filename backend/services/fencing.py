"""Fencing for writes made under the nexora-operation-lock Lease, and the outcomes of a recovery.

A Lease alone does not make a write safe: a holder that stalls past its lease (a long GC pause, a frozen VM, a
lost network) can wake up and write after another operation has taken the expired Lease over. Every mutating
write NEXORA makes to a release target therefore proves ownership twice, at write time:

1. The Lease is renewed immediately before the write. The renewal is a replace conditioned on the Lease's
   resourceVersion and checks that the holder is still this operation, so a lost or taken-over Lease is
   noticed before anything is written (``FencedOut``).
2. The write itself carries JSON-patch ``test`` operations, evaluated atomically by the API server:
   ``nexora.io/fence`` (a per-Deployment counter, incremented by every operation when it starts) and
   ``nexora.io/fence-holder`` must still be this operation's, and for a rollback or restore the Deployment's
   ``metadata.generation`` must still be the one this operation's own patch produced. A newer token means a
   newer operation owns the Deployment (``FencedOut``); a newer generation with our token means someone changed
   the Deployment outside NEXORA's lock (an operator's ``kubectl``), so recovery must not overwrite it
   (``Superseded``).

The token lives on the Deployment, not on the Lease, because the Lease is deleted on release (a counter on the
Lease would restart at zero) while the Deployment and its annotations persist.

This module performs no I/O: it builds the operations and classifies a refused write from a fresh read.
"""

FENCE = "nexora.io/fence"
FENCE_HOLDER = "nexora.io/fence-holder"

# Outcomes of a rollback or restore (rollback_events.status) and of a release refused part-way.
RECOVERED = "recovered"
ROLLBACK_FAILED = "rollback_failed"
SUPERSEDED = "superseded_by_newer_deployment"
FENCED_OUT = "fenced_out"
INTERRUPTED = "interrupted"
ATTEMPTING = "attempting"
OUTCOMES = (RECOVERED, ROLLBACK_FAILED, SUPERSEDED, FENCED_OUT, INTERRUPTED)


class FencedOut(Exception):
    """This operation no longer owns the lock: the Lease is held by another holder or has gone, or the
    Deployment carries a newer fence token. Nothing may be written, and recovery must not be attempted."""

    outcome = FENCED_OUT


class Superseded(Exception):
    """The Deployment changed after this operation's own write (a newer generation under the same fence):
    someone deployed over it. Recovery is abandoned rather than overwriting the newer deployment."""

    outcome = SUPERSEDED


def pointer(key):
    """JSON pointer segment for an annotation key (RFC 6901: ~ -> ~0, / -> ~1)."""
    return key.replace("~", "~0").replace("/", "~1")


def annotation_path(key):
    return "/metadata/annotations/" + pointer(key)


def token_of(deployment):
    """The fence token a Deployment carries (0 when it has none or it is malformed)."""
    value = str((((deployment or {}).get("metadata") or {}).get("annotations") or {}).get(FENCE, ""))
    return int(value) if value.isdigit() else 0


def holder_of(deployment):
    return (((deployment or {}).get("metadata") or {}).get("annotations") or {}).get(FENCE_HOLDER, "")


def claim_operations(deployment, token, holder):
    """Operations that stamp a new token on `deployment`. The resourceVersion test makes the claim atomic: if
    anything wrote the Deployment since it was read (including another operation's claim), the claim fails."""
    metadata = deployment.get("metadata") or {}
    operations = [{"op": "test", "path": "/metadata/resourceVersion", "value": metadata.get("resourceVersion")}]
    if metadata.get("annotations"):
        operations += [{"op": "add", "path": annotation_path(FENCE), "value": str(token)},
                       {"op": "add", "path": annotation_path(FENCE_HOLDER), "value": holder}]
    else:
        operations.append({"op": "add", "path": "/metadata/annotations", "value": {FENCE: str(token), FENCE_HOLDER: holder}})
    return operations


def guard_operations(token, holder, generation=None):
    """`test` operations a fenced write starts with. `generation` is given for a rollback/restore: the write
    applies only while the Deployment is still the one this operation itself produced."""
    operations = [{"op": "test", "path": annotation_path(FENCE), "value": str(token)},
                  {"op": "test", "path": annotation_path(FENCE_HOLDER), "value": holder}]
    if generation is not None:
        operations.append({"op": "test", "path": "/metadata/generation", "value": int(generation)})
    return operations


def refused(current, token, holder, generation=None):
    """The exception for a fenced write the API server refused, judged from a fresh read of the Deployment.
    Returns None when the read shows nothing that explains the refusal (the caller treats it as a failure)."""
    if current is None:
        return FencedOut("the Deployment could not be read after the fenced write was refused")
    if token is None:
        # A fenced write by an operation that never claimed a token: refused, and said so (not a crash).
        return FencedOut("this operation holds no fence token on the Deployment (it never claimed one)")
    found, owner = token_of(current), holder_of(current)
    if found != int(token) or owner != holder:
        return FencedOut(f"the Deployment carries fence {found} held by {owner or 'nobody'}; this operation holds "
                         f"fence {token}")
    actual = (current.get("metadata") or {}).get("generation")
    if generation is not None and actual != int(generation):
        return Superseded(f"the Deployment is at generation {actual}; this operation's own write produced "
                          f"generation {generation}")
    return None


def outcome_of(exc, default=ROLLBACK_FAILED):
    """Recorded outcome for an exception raised while restoring."""
    return getattr(exc, "outcome", None) if isinstance(exc, (FencedOut, Superseded)) else default
