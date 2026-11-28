from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(ROOT / ".env"), extra="ignore")
    database_url: str = f"sqlite:///{ROOT / 'data/nexora.db'}"
    admin_token: str = ""
    access_users_json: str = "{}"
    api_latency_target_seconds: float = 0.5
    generation_target_seconds: float = 120
    metrics_pushgateway_url: str = ""
    grafana_logs_url: str = ""
    grafana_traces_url: str = ""
    github_token: str = ""
    github_auth_mode: str = "token"
    github_repository: str = ""
    # Used for personal GitHub account tokens only when no Kubernetes credential
    # Secret is reachable (plain local uvicorn runs). Same trust level as .env.
    github_credentials_file: str = str(ROOT / "data/github-credentials.json")
    ollama_url: str = "http://localhost:11434"
    ollama_num_thread: int = 1
    ollama_num_ctx: int = 4096
    ollama_keep_alive: str = "60s"
    ollama_model: str = "codellama:latest"
    generation_mode: str = "llm"
    chroma_path: str = str(ROOT / "data/chroma")
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    kube_namespace: str = "nexora"
    kubeconfig: str = ""
    kube_read_config: str = ""
    kube_write_config: str = ""
    prometheus_url: str = "http://localhost:9090"
    grafana_url: str = "http://localhost:3000/d/nexora/nexora-ai"
    rollout_timeout: int = 120
    validation_namespace: str = "nexora-validation"
    validation_image: str = ""
    validation_kubeconfig: str = ""
    validation_timeout_seconds: int = 140


@lru_cache
def settings():
    return Settings()
