from datetime import datetime, timezone
import httpx
from fastapi import APIRouter, HTTPException
from backend.core.config import settings

router = APIRouter(tags=["Monitoring"])
QUERIES = {
    "cpu_cores": 'sum(rate(container_cpu_usage_seconds_total{namespace="nexora",container="app"}[5m]))',
    "memory_bytes": 'sum(container_memory_working_set_bytes{namespace="nexora",container="app"})',
    "ready_pods": 'sum(kube_pod_status_ready{namespace="nexora",condition="true"})',
    "restarts": 'sum(kube_pod_container_status_restarts_total{namespace="nexora"})',
    "requests_per_second": 'sum(rate(http_requests_total{namespace="nexora"}[5m]))',
    "error_rate": '(sum(rate(http_requests_total{namespace="nexora",status=~"5.."}[5m])) or (sum(rate(http_requests_total{namespace="nexora"}[5m])) * 0)) / clamp_min(sum(rate(http_requests_total{namespace="nexora"}[5m])), 0.000001)',
    "p95_latency_seconds": 'histogram_quantile(0.95, sum by(le) (rate(http_request_duration_seconds_bucket{namespace="nexora"}[5m])))',
    "available_replicas": 'sum(kube_deployment_status_replicas_available{namespace="nexora"})',
}


@router.get("/api/monitoring")
def metrics():
    values = {}
    try:
        with httpx.Client(timeout=8) as client:
            for name, query in QUERIES.items():
                query = query.replace('namespace="nexora"', f'namespace="{settings().kube_namespace}"')
                response = client.get(settings().prometheus_url + "/api/v1/query", params={"query": query})
                response.raise_for_status()
                data = response.json()
                if data.get("status") != "success":
                    raise ValueError("Prometheus rejected query")
                values[name] = data["data"]["result"]
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        raise HTTPException(503, "Prometheus metrics unavailable; verify port-forward and ServiceMonitor") from exc
    return {
        "status": "connected",
        "metrics": values,
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "grafana_url": settings().grafana_url,
        "note": "Empty series mean no matching data; they are not zero values.",
    }
