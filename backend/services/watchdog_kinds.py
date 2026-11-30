"""Which event kinds each watchdog check can report (so a clean check resolves all of them)."""
KINDS = {
    "generation_jobs": {"generation_stalled"},
    "worker": {"worker_down"},
    "heartbeats": {"heartbeat_missed", "heartbeat_failed"},
    "ollama": {"ollama_unavailable"},
    "vector_store": {"vector_store_unavailable"},
    "selftest": {"selftest_failed"},
    "kubernetes": {"validation_job_stuck", "lease_expired", "deployment_stuck"},
    "ci": {"ci_stuck", "ci_failed"},
}
