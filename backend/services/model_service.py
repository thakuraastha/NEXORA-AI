"""Discover installed local models without accepting user-supplied network endpoints."""

import httpx
import json
from backend.core.config import ROOT
from fastapi import HTTPException
from backend.core.config import settings
from backend.services.model_catalog import MODEL_GUIDANCE


def models_paused():
    if not __import__("os").getenv("KUBERNETES_SERVICE_HOST"):
        return False
    try:
        from backend.services.kubernetes_service import KubernetesService

        return KubernetesService().raw("ollama")["spec"].get("replicas", 1) == 0
    except Exception:
        return False


def installed_models():
    cfg = settings()
    if models_paused():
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
        evidence_file = ROOT / "data/model-benchmarks.json"
        try:
            observed = json.loads(evidence_file.read_text())
        except (OSError, ValueError):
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
            "runtime": "kubernetes" if __import__("os").getenv("KUBERNETES_SERVICE_HOST") else "local",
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
