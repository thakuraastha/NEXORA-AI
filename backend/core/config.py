from functools import lru_cache
from pathlib import Path
import json
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    # Settings carry tokens: validation errors must never echo submitted values.
    model_config = SettingsConfigDict(env_file=str(ROOT / ".env"), extra="ignore", hide_input_in_errors=True)
    database_url: str = f"sqlite:///{ROOT / 'data/nexora.db'}"
    admin_token: str = ""
    access_users_json: str = "{}"
    # Self-service developer accounts (multi-tenant Phase 1). Registration is open by the owner's choice; the
    # guards below bound what anonymous sign-ups can cost on the single VM.
    registration_open: bool = True
    registration_max_users: int = 25
    registration_per_hour: int = 5
    token_default_days: int = 90
    token_max_days: int = 365
    github_oauth_client_id: str = ""
    api_latency_target_seconds: float = 0.5
    generation_target_seconds: float = 120
    metrics_pushgateway_url: str = ""
    grafana_logs_url: str = ""
    github_token: str = ""
    github_auth_mode: str = "token"
    github_repository: str = ""
    # Used for personal GitHub account tokens only when no Kubernetes credential
    # Secret is reachable (plain local uvicorn runs). Same trust level as .env.
    github_credentials_file: str = str(ROOT / "data/github-credentials.json")
    ollama_url: str = "http://localhost:11434"
    ollama_num_thread: int | None = None
    ollama_num_ctx: int = 16384
    ollama_num_predict: int = 8192
    # Upper bound for the per-request KV cache; caps the context of models without grouped-query attention.
    ollama_kv_cache_mb: int = 2048
    ollama_timeout_seconds: float = 300
    ollama_keep_alive: str = "60s"
    ollama_model: str = "qwen2.5-coder:7b"
    generation_mode: str = "llm"
    chroma_path: str = str(ROOT / "data/chroma")
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    kube_namespace: str = "nexora"
    # Staging namespace for the applications NEXORA releases (kubernetes/staging.yaml); production is kube_namespace.
    staging_namespace: str = "nexora-staging"
    kubeconfig: str = ""
    kube_read_config: str = ""
    kube_write_config: str = ""
    prometheus_url: str = "http://localhost:9090"
    grafana_url: str = "http://localhost:3000/d/nexora/nexora-ai"
    # Single rollout deadline for a controller that cannot observe pods and events (the wait_healthy fallback).
    # Recovery is verified with the same phased verifier and deadlines as a release.
    rollout_timeout: int = 120
    # A rollback_events row still "attempting" after this long, with no live operation Lease for its Deployment, is
    # an operation that died mid-recovery: the recovery sweep marks it "interrupted" with what is running now. It
    # must exceed the longest legitimate restore (the verifier's worst case plus the Lease's renewal slack).
    interrupted_after_seconds: int = 1800
    # How often the recovery sweep (journaled outcomes, interrupted rollbacks) runs after its startup pass.
    recovery_sweep_seconds: int = 300
    # A new release is verified in three phases, each with its own deadline, so a rejection names the phase that
    # ran out of time (backend/services/rollout_verification.py):
    # - startup: from the patch until every candidate container runs and has passed its startupProbe. Releases get
    #   startupProbe periodSeconds 3 x failureThreshold 30 = 90 s, and kubernetes/deployment.yaml sets
    #   progressDeadlineSeconds 90, so the kubelet and the Deployment controller give up at the same point.
    # - readiness: from startup until the pods are Ready and the Deployment has converged. The readinessProbe
    #   runs every 3 s, so 15 s is five probe periods, enough for one success plus retiring the old replica.
    # - stabilization: the stability window. Every candidate pod must stay Ready with no restart for this long
    #   (after NEXORA's own /health check) before the release is accepted. 15 s is five readiness periods.
    # Worst case 90 + 15 + 15 = 120 s, the same budget the single rollout_timeout gave before.
    startup_deadline_seconds: int = 90
    readiness_deadline_seconds: int = 15
    stabilization_seconds: int = 15
    validation_namespace: str = "nexora-validation"
    validation_image: str = ""
    validation_kubeconfig: str = ""
    validation_timeout_seconds: int = 140
    # Optional Localhost AppArmor profile for validation pods (e.g. nexora-workload), so the
    # runner can stop its own server. Empty keeps the runtime default profile.
    validation_apparmor_profile: str = ""
    # Self-healing: Alertmanager authenticates with this token (it can only report detections),
    # and only Deployments in these namespaces are ever remediated. NEXORA never heals itself.
    healing_webhook_token: str = ""
    healing_namespaces: str = "nexora-chaos"
    healing_validation_seconds: int = 150
    # Watchdog deadlines. A running generation must heartbeat (every 30 s) and finish in time;
    # a CI run queued or running longer than its deadline is stuck.
    watchdog_enabled: bool = True
    watchdog_job_heartbeat_seconds: int = 180
    watchdog_generation_deadline_seconds: int = 2700
    watchdog_ci_deadline_seconds: int = 3600
    # Incident memory retention: unverified records age out sooner than verified (trusted) knowledge.
    incident_retention_untrusted_days: int = 90
    incident_retention_trusted_days: int = 365
    # Read-only credential used only by the watchdog to read GitHub Actions run results (CI/CD
    # reliability metrics, failed and stuck runs). Never used to write to GitHub.
    github_ci_read_token: str = ""
    # Research comparison (spec baselines): E = complete NEXORA, D = AI + RAG, C = AI without RAG, B = conventional
    # automation (Kubernetes only). This is only the default; the operator-set value stored in the database
    # (PUT /api/research/baseline) wins and is read at the start of every healing run.
    research_baseline: str = "E"

    @field_validator("research_baseline")
    @classmethod
    def validate_baseline(cls, value):
        value = value.strip().upper()
        if value not in {"B", "C", "D", "E"}:
            raise ValueError("RESEARCH_BASELINE must be one of B, C, D, E")
        return value

    @field_validator("access_users_json")
    @classmethod
    def validate_users(cls, value):
        try:
            users = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"ACCESS_USERS_JSON is not valid JSON (line {exc.lineno}, column {exc.colno})") from None
        if not isinstance(users, dict):
            raise ValueError("ACCESS_USERS_JSON must be an object")
        for name, user in users.items():
            if not isinstance(name, str) or not isinstance(user, dict) or user.get("role") not in {"viewer", "developer", "operator"} or not isinstance(user.get("token"), str) or not user["token"]:
                raise ValueError("Each workspace user requires a token and viewer/developer/operator role")
        return value


@lru_cache
def settings():
    return Settings()
