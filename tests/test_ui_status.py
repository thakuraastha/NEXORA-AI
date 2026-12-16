"""The shared UI status vocabulary: every backend state maps to one of eight canonical states."""

import importlib.util

import pytest

from backend.core.config import ROOT

spec = importlib.util.spec_from_file_location("nexora_ui_status", ROOT / "frontend" / "status.py")
status = importlib.util.module_from_spec(spec)
spec.loader.exec_module(status)

CANONICAL = {"pending", "running", "successful", "failed", "blocked", "degraded", "recovered", "not_run"}

# Status values emitted by backend/ (grep of status/state/stage/outcome assignments and GitHub/Argo values the
# backend passes through), grouped by entity. Each must map onto a canonical state, never "unknown".
BACKEND_STATUSES = {
    "healing runs": ["detected", "diagnosing", "validating", "awaiting_approval", "validation_failed", "approved",
                     "healed", "redeploy_failed", "needs_human", "cleared", "superseded", "rejected", "failed", "stale",
                     "skipped_baseline", "recoverable"],
    "operational events": ["open", "recovering", "escalated", "resolved"],
    "heartbeats and alerts": ["ok", "failed", "firing", "resolved"],
    "generation jobs": ["queued", "running", "validating", "saving", "awaiting_approval", "releasing", "completed",
                        "review_blocked", "failed", "cancelled", "recoverable", "interrupted"],
    "validation runs and release requests": ["queued", "running", "passed", "failed", "unavailable", "recoverable",
                                             "releasing", "completed"],
    "pipeline runs (local)": ["requested", "dispatch_requested", "locally_approved", "healthy", "deployment_failed",
                              "operation_error"],
    "GitHub workflow runs": ["queued", "in_progress", "waiting", "pending", "completed", "success", "failure",
                             "cancelled", "skipped", "timed_out", "action_required", "neutral", "stale",
                             "startup_failure"],
    "deliveries and releases": ["awaiting approval", "deploying", "healthy", "failed", "needs reconciliation",
                                "failed → recovered", "pending", "success", "failure", "error", "inactive",
                                "in_progress", "queued"],
    "rollbacks and deployments": ["attempting", "recovered", "rollback_failed", "healthy", "deployment_failed",
                                  "lock_recovered", "not_ready", "paused", "not_verified"],
    "incident validation and deployment": ["not_run", "passed", "failed", "not_deployed", "awaiting_approval",
                                           "deployed", "rolled_back", "rejected", "unverified"],
    "incident outcomes": ["resolved: validated fix deployed", "fix deployed then rolled back",
                          "fix deployed but not verified; the deployment was changed by another actor",
                          "proposed fix failed isolated validation",
                          "fix passed isolated validation, not yet deployed", "unresolved"],
    "integrations and experiments": ["Connected", "Configured", "Not configured", "Unavailable", "partial",
                                     "connected", "observed", "not_run", "paused to save resources", "unavailable"],
    "GitOps and Argo Rollouts": ["Synced", "OutOfSync", "Healthy", "Degraded", "Progressing", "Missing",
                                 "Suspended", "Paused"],
    "repository and generated changes": ["review_required", "publishing", "needs_reconciliation", "starting"],
}
ALL = sorted({value for values in BACKEND_STATUSES.values() for value in values})


def test_exactly_eight_canonical_states_plus_unknown():
    assert set(status.STATES) == CANONICAL | {"unknown"}
    assert set(status.MAPPING.values()) == CANONICAL


@pytest.mark.parametrize("value", ALL)
def test_every_backend_status_maps_to_a_canonical_state(value):
    assert status.resolve(value) in CANONICAL, value


@pytest.mark.parametrize("value", [None, "", "  ", "totally_new_state", "SUCCESSFUL-ish", "Unknown", 42])
def test_unknown_values_stay_visibly_unknown_never_success(value):
    assert status.resolve(value) == "unknown"
    assert ":gray-badge[:material/help: Unknown]" in status.badge(value)
    assert status.label(value).startswith("Unknown")
    assert status.hint(value)


@pytest.mark.parametrize("value, state", [
    ("success", "successful"), ("failure", "failed"), ("redeploy_failed", "failed"), ("needs_human", "blocked"),
    ("awaiting_approval", "blocked"), ("unverified", "degraded"), ("healed", "recovered"), ("cleared", "recovered"),
    ("queued", "pending"), ("running", "running"), ("rolled_back", "recovered"), ("escalated", "blocked"),
    ("superseded", "blocked"), ("cancelled", "blocked"), ("interrupted", "failed"),
    ("fix deployed then rolled back", "failed"),
])
def test_named_states(value, state):
    assert status.resolve(value) == state


def test_badges_hints_and_labels_are_consistent():
    for value in ALL:
        state = status.resolve(value)
        name, colour, icon, _ = status.STATES[state]
        assert status.badge(value).startswith(f":{colour}-badge[{icon} {name}]")
        assert status.icon(value) == icon
        assert status.label(value).startswith(name)
        assert bool(status.hint(value)) == (state in {"failed", "blocked", "degraded"}), value
    assert status.label("redeploy_failed") == "Failed (redeploy_failed)"
    assert status.label("Failed") == "Failed"
    assert "needs_human" in status.badge("needs_human") and "diagnosis" in status.hint("needs_human")


def test_raw_values_cannot_break_badge_markdown():
    rendered = status.badge("weird]` [:red-badge[x]")
    assert rendered.startswith(":gray-badge[:material/help: Unknown]")
    assert rendered.count("[") == 1 and rendered.count("]") == 1
