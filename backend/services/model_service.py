"""Discover installed local models without accepting user-supplied network endpoints."""

import httpx
from fastapi import HTTPException
from backend.core.config import settings


def installed_models():
    cfg = settings()
    try:
        response = httpx.get(cfg.ollama_url.rstrip("/") + "/api/tags", timeout=5)
        response.raise_for_status()
        data = response.json()
        models = []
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
                    }
                )
        return {
            "provider": "ollama",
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
