"""Which event kinds each watchdog check can report (so a clean check resolves all of them)."""
KINDS = {
    "generation_jobs": {"generation_stalled"},
    "worker": {"worker_down"},
    "heartbeats": {"heartbeat_missed", "heartbeat_failed"},
    "ollama": {"ollama_unavailable"},
    "model_output": {"model_output_loop", "model_output_malformed"},
    "vector_store": {"vector_store_unavailable"},
    "selftest": {"selftest_failed"},
    "kubernetes": {"validation_job_stuck", "lease_expired", "deployment_stuck"},
    "kubernetes_events": {"kubernetes_warning"},
    "argocd": {"argocd_out_of_sync", "argocd_degraded"},
    "ci": {"ci_stuck", "ci_failed"},
}

# Correlation signals: context for an incident, never an incident on their own. They are recorded and
# join an open correlation group (its incident or self-healing run) but are never recovered or escalated,
# never make a group look like an incident, and are left out of MTTR (they resolve by ageing out).
SIGNAL_KINDS = frozenset(KINDS["kubernetes_events"] | KINDS["argocd"])
