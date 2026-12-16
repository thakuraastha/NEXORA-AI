"""Discover installed local models without accepting user-supplied network endpoints."""

import httpx
import json
from backend.core.config import ROOT
from fastapi import HTTPException
from backend.core.config import settings
from backend.services.model_catalog import MODEL_GUIDANCE


def in_cluster_ollama():
    """True when OLLAMA_URL targets the in-cluster Ollama Service (not the Mac host's Ollama)."""
    from urllib.parse import urlparse

    host = urlparse(settings().ollama_url).hostname or ""
    return bool(__import__("os").getenv("KUBERNETES_SERVICE_HOST")) and (host == "ollama" or host.startswith("ollama."))


def runtime_name():
    if in_cluster_ollama():
        return "kubernetes"
    return "host" if __import__("os").getenv("KUBERNETES_SERVICE_HOST") else "local"


def model_workload():
    """In-cluster Ollama only: "paused" (scaled to zero), "starting" (scaled up, not ready) or "ready"; else None."""
    if not in_cluster_ollama():
        return None
    try:
        from backend.services.kubernetes_service import KubernetesService

        data = KubernetesService().raw("ollama")
    except Exception:
        return None
    if data["spec"].get("replicas", 1) == 0:
        return "paused"
    return "ready" if (data.get("status") or {}).get("readyReplicas", 0) >= 1 else "starting"


def models_paused():
    return model_workload() == "paused"


def latest_model_benchmark():
    """Newest report of scripts/benchmark_models.py (timestamped files); the legacy single file as a fallback."""
    reports = sorted((ROOT / "data/model-benchmarks").glob("model-benchmarks-*.json"))
    legacy = ROOT / "data/model-benchmarks.json"
    return reports[-1] if reports else legacy if legacy.is_file() else None


def installed_models():
    cfg = settings()
    workload = model_workload()
    if workload == "starting":
        return {
            "provider": "ollama",
            "runtime": "kubernetes",
            "connected": False,
            "starting": True,
            "default_model": cfg.ollama_model,
            "models": [],
            "message": "Local models are starting. This usually takes 10–30 seconds; refresh models in a moment.",
        }
    if workload == "paused":
        return {
            "provider": "ollama",
            "runtime": "kubernetes",
            "connected": False,
            "paused": True,
            "default_model": cfg.ollama_model,
            "models": [],
            "message": "Local models are paused to keep your Mac light. Start models only when you need AI generation or chat. Instant starters and saved projects remain available.",
        }
    try:
        response = httpx.get(cfg.ollama_url.rstrip("/") + "/api/tags", timeout=5)
        response.raise_for_status()
        data = response.json()
        models = []
        try:
            observed = json.loads(latest_model_benchmark().read_text())
        except (OSError, ValueError, AttributeError):
            observed = {}
        evidence = {row["model"]: row for row in observed.get("rows", [])}
        for item in data.get("models", []):
            name = item.get("name")
            if isinstance(name, str) and name:
                details = httpx.post(cfg.ollama_url.rstrip("/") + "/api/show", json={"model": name}, timeout=5)
                details.raise_for_status()
                metadata = details.json()
                if "completion" not in metadata.get("capabilities", []) or metadata.get("remote_host"):
                    continue
                models.append(
                    {
                        "name": name,
                        "size_bytes": item.get("size", 0),
                        "family": item.get("details", {}).get("family", ""),
                        "digest": item.get("digest"),
                        "observed": {
                            key: evidence.get(name, {}).get(key)
                            for key in ["tasks", "passed_tasks", "generation_seconds", "tokens_per_second"]
                        },
                        "benchmark_scope": observed.get("scope", "No observed benchmark recorded"),
                        **MODEL_GUIDANCE.get(
                            name,
                            {
                                "profile": "Installed model",
                                "reason": "No local recommendation or observed benchmark is recorded for this model.",
                            },
                        ),
                    }
                )
        return {
            "provider": "ollama",
            "runtime": runtime_name(),
            "connected": True,
            "default_model": cfg.ollama_model,
            "models": sorted(models, key=lambda item: item["name"]),
            "message": "Local Ollama is connected",
        }
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        return {
            "provider": "ollama",
            "connected": False,
            "default_model": cfg.ollama_model,
            "models": [],
            "message": "Ollama is unavailable. Start Ollama, then refresh your models.",
        }


def validate_model(name):
    catalog = installed_models()
    if not catalog["connected"]:
        raise HTTPException(503, catalog["message"])
    if name not in {item["name"] for item in catalog["models"]}:
        raise HTTPException(
            422, "This model is not installed in local Ollama. Refresh the model list and choose again."
        )
    return name
