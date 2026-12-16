"""One status vocabulary for every page: backend states map onto eight canonical states.

Unknown or missing backend values map to a visible "unknown" badge, never to success.
"""
import re

import streamlit as st

# canonical state -> (label, badge colour, material icon, default remediation hint)
STATES = {
    "pending": ("Pending", "gray", ":material/schedule:", None),
    "running": ("Running", "blue", ":material/progress_activity:", None),
    "successful": ("Successful", "green", ":material/check_circle:", None),
    "failed": ("Failed", "red", ":material/error:",
               "Open the recorded evidence (job results, events, logs) for the cause, fix it, then retry."),
    "blocked": ("Blocked", "orange", ":material/block:",
                "This cannot continue until someone acts; review the evidence and take the named decision."),
    "degraded": ("Degraded", "yellow", ":material/warning:",
                 "Partly working or unverified; check health and the latest evidence before relying on it."),
    "recovered": ("Recovered", "violet", ":material/healing:", None),
    # did not execute at all (a skipped job, or a run GitHub never started): nothing passed or failed
    "not_run": ("Not run", "gray", ":material/do_not_disturb_on:", None),
    "unknown": ("Unknown", "gray", ":material/help:",
                "The backend reported a state this page does not recognise; inspect the raw record."),
}

# Every backend status value found in backend/ (healing runs, deliveries and releases, CI runs, generation
# jobs, operational events, incidents, rollbacks, heartbeats, alerts, integrations, GitOps, Argo Rollouts).
MAPPING = {
    # pending: accepted or detected, nothing has started yet
    "queued": "pending", "requested": "pending", "pending": "pending", "waiting": "pending",
    "detected": "pending", "dispatch_requested": "pending", "not_deployed": "pending",
    "starting": "pending",
    # running
    "running": "running", "in_progress": "running", "diagnosing": "running", "validating": "running",
    "approved": "running", "saving": "running", "attempting": "running", "recovering": "running",
    "locally_approved": "running", "deploying": "running", "publishing": "running", "progressing": "running",
    "releasing": "running",
    # successful
    "success": "successful", "completed": "successful", "healthy": "successful", "passed": "successful",
    "ok": "successful", "deployed": "successful", "observed": "successful", "connected": "successful",
    "configured": "successful", "synced": "successful", "neutral": "successful",
    # failed
    "failed": "failed", "failure": "failed", "error": "failed", "validation_failed": "failed",
    "redeploy_failed": "failed", "deployment_failed": "failed", "rollback_failed": "failed",
    "static_checks_failed": "failed", "timed_out": "failed", "startup_failure": "failed",
    "interrupted": "failed", "missing": "failed", "fix deployed then rolled back": "failed",
    "proposed fix failed isolated validation": "failed",
    # blocked: waiting on a person or stopped before completion
    "awaiting_approval": "blocked", "awaiting approval": "blocked", "needs_human": "blocked",
    "needs_reconciliation": "blocked", "needs reconciliation": "blocked", "operation_error": "blocked",
    "escalated": "blocked", "rejected": "blocked", "superseded": "blocked", "inactive": "blocked",
    "cancelled": "blocked", "action_required": "blocked", "stale": "blocked", "recoverable": "blocked",
    "paused": "blocked", "paused to save resources": "blocked", "suspended": "blocked",
    "review_required": "blocked", "review_blocked": "blocked", "not configured": "blocked",
    "fix passed isolated validation, not yet deployed": "blocked",
    # degraded: partly working, unverified, or an active fault signal
    "degraded": "degraded", "unverified": "degraded", "not_verified": "degraded", "not_ready": "degraded",
    "partial": "degraded", "unavailable": "degraded", "open": "degraded", "firing": "degraded",
    "outofsync": "degraded", "unresolved": "degraded",
    "fix deployed but not verified": "degraded",
    "overdue": "degraded",  # derived in the UI: a heartbeat silent past its deadline
    # not run: nothing executed, so there is no result to report
    "not_run": "not_run", "skipped": "not_run", "skipped_baseline": "not_run",
    # recovered: a fault happened and the service was restored
    "healed": "recovered", "recovered": "recovered", "cleared": "recovered", "resolved": "recovered",
    "rolled_back": "recovered", "lock_recovered": "recovered", "failed → recovered": "recovered",
}

# Specific, actionable hints where the generic one for the canonical state is not precise enough.
HINTS = {
    "awaiting_approval": "Review the validated plan or tested image, then approve or reject it.",
    "awaiting approval": "Review the tested image and readiness checks, then approve or reject it.",
    "needs_human": "No bounded automatic remediation applies; review the diagnosis and fix it manually.",
    "needs_reconciliation": "Reconcile the actual cluster result before retrying.",
    "needs reconciliation": "Reconcile the actual cluster result before retrying.",
    "operation_error": "Reconcile the actual cluster result before retrying.",
    "escalated": "Automatic recovery is exhausted or unsafe; an operator must investigate the signal.",
    "rejected": "An operator rejected the plan; the workload is unchanged. Remediate manually or start a new run.",
    "superseded": "A newer run for the same failure replaced this one; follow that run.",
    "stale": "The Deployment changed after this plan was validated; start a new run for the current version.",
    "inactive": "A newer delivery replaced this one; follow the newest delivery.",
    "cancelled": "Stopped before completion; start it again if it is still needed.",
    "skipped": "The job did not run because a condition or an earlier job prevented it; open the workflow.",
    "paused": "Paused deliberately; resume or promote it once its evidence is reviewed.",
    "paused to save resources": "Paused deliberately to save resources; start it from Workspace tools when needed.",
    "not configured": "Not configured in this backend; configure the integration to retrieve live state.",
    "review_required": "Review the generated change before it can be published.",
    "review_blocked": "The generated source has error findings that block approval; open its review to see them, "
                      "then fix the source or regenerate.",
    "validation_failed": "The proposed fix failed isolated validation; review the diagnosis and evidence.",
    "redeploy_failed": "Post-deploy verification failed; check whether the template was reverted, then diagnose.",
    "deployment_failed": "Rollout did not become healthy; inspect events and logs, or use Recovery to roll back.",
    "rollback_failed": "The previous template could not be restored; inspect the Deployment directly.",
    "interrupted": "Stopped by a restart before completion; submit it again.",
    "recoverable": "Stopped by a restart before completion and not repeated automatically: retry a generation or "
                   "validation, or inspect a release before releasing again with a new request.",
    "releasing": "A release of this project is in progress; follow it in the deployment history.",
    "unverified": "Deployed but not verified because another actor changed the Deployment; verify it manually.",
    "fix deployed but not verified": "Another actor changed the Deployment; verify the running state manually.",
    "fix deployed then rolled back": "The deployed fix failed verification and was reverted; propose a different fix.",
    "unavailable": "The integration did not answer; check its connectivity and retry.",
    "open": "Fault signal active; follow its incident or recovery attempts below.",
    "firing": "Alert active; follow its incident or recovery attempts.",
    "overdue": "Silent past its deadline; check that the reporting job or timer still runs.",
    "unresolved": "No verified fix is recorded; diagnose it on Troubleshoot or start a self-healing run.",
}


def _key(value):
    return re.sub(r"\s+", " ", str(value).strip().lower())


def resolve(value):
    """Return the canonical state for a backend status value; unknown values stay unknown."""
    if value is None or str(value).strip() == "":
        return "unknown"
    key = _key(value)
    for candidate in (key, key.split(":")[0].strip(), key.split(";")[0].strip()):
        if candidate in MAPPING:
            return MAPPING[candidate]
    return "unknown"


def hint(value):
    """One-line remediation for failed, blocked, degraded or unknown states; None otherwise."""
    state = resolve(value)
    if state not in {"failed", "blocked", "degraded", "unknown"}:
        return None
    key = _key(value) if value is not None else ""
    for candidate in (key, key.split(":")[0].strip(), key.split(";")[0].strip()):
        if candidate in HINTS:
            return HINTS[candidate]
    return STATES[state][3]


def _raw(value):
    text = re.sub(r"[^A-Za-z0-9 _.,:;→-]", "", "" if value is None else str(value))
    return text.strip()[:60]


def label(value):
    """Plain text for expander titles, selectboxes and table cells, e.g. 'Failed (redeploy_failed)'."""
    name = STATES[resolve(value)][0]
    raw = _raw(value) or "missing"
    return name if raw.lower() == name.lower() else f"{name} ({raw})"


def icon(value):
    return STATES[resolve(value)][2]


def badge(value):
    """Markdown badge with icon, label and colour, followed by the raw backend value."""
    name, colour, symbol, _ = STATES[resolve(value)]
    raw = _raw(value) or "missing"
    suffix = "" if raw.lower() == name.lower() else f" `{raw}`"
    return f":{colour}-badge[{symbol} {name}]{suffix}"


def show(value, caption=None):
    """Render the badge and, for failed, blocked, degraded or unknown states, its remediation hint."""
    st.markdown(badge(value) + (" " + caption if caption else ""))
    advice = hint(value)
    if advice:
        st.caption(advice)


def approval_line(approval):
    """Who approved which exact artifact, from an approval record: approver, role, time, hash, commit, digest."""
    if not approval:
        return None

    def short(value, keep=16):
        return value if len(value) <= keep + 1 else value[:keep] + "…"

    when = (approval.get("approved_at") or "")[:19].replace("T", " ")
    parts = [f"Approved by {approval.get('approver') or 'unknown'} ({approval.get('approver_role') or 'unknown'})"]
    if when:
        parts.append(when + " UTC")
    if approval.get("content_hash"):
        parts.append("hash " + short(approval["content_hash"]))
    if approval.get("source_revision"):
        parts.append("commit " + approval["source_revision"][:12])
    if approval.get("image_digest"):
        parts.append("digest " + short(approval["image_digest"], 23))
    return " · ".join(parts)
