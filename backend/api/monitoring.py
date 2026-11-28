from datetime import datetime, timezone
import asyncio
import httpx
from fastapi import APIRouter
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
    "backend_api_p95": 'histogram_quantile(0.95, sum by(le) (rate(nexora_api_duration_seconds_bucket{route!~"/api/generate|/api/generation-plans|/api/projects/.*/(chat|validate)|/api/deployments/.*/(release|rollback|preflight)|/api/deliveries/.*/approve"}[5m])))',
    "generation_p95": "histogram_quantile(0.95, sum by(le) (rate(nexora_model_duration_seconds_bucket[15m])))",
    "backend_error_rate": '(sum(rate(nexora_api_requests_total{status=~"5.."}[5m])) or (sum(rate(nexora_api_requests_total[5m])) * 0)) / clamp_min(sum(rate(nexora_api_requests_total[5m])),0.001)',
    "deployment_duration": 'sum(rate(nexora_operation_duration_seconds_sum{operation="deployment"}[15m])) / clamp_min(sum(rate(nexora_operation_duration_seconds_count{operation="deployment"}[15m])),0.001)',
    "available_replicas": 'sum(kube_deployment_status_replicas_available{namespace="nexora"})',
}


async def collect(range_seconds=0, project_id=None):
    values, failures = {}, {}
    async with httpx.AsyncClient(timeout=8) as client:

        def scoped(name, expression):
            expression = expression.replace('namespace="nexora"', f'namespace="{settings().kube_namespace}"')
            if project_id is not None and "namespace=" in expression:
                workload = f"project-{project_id}-preview"
                label = (
                    ('deployment="' + workload + '"')
                    if name == "available_replicas"
                    else ('service="' + workload + '"')
                    if name in {"requests_per_second", "error_rate", "p95_latency_seconds"}
                    else ('pod=~"' + workload + '-.+"')
                )
                expression = expression.replace(
                    f'namespace="{settings().kube_namespace}"', f'namespace="{settings().kube_namespace}",{label}'
                )
            return expression

        async def query(name, expression):
            import time

            params = {"query": expression}
            if range_seconds:
                params.update(start=time.time() - range_seconds, end=time.time(), step=30)
            try:
                response = await client.get(
                    settings().prometheus_url + ("/api/v1/query_range" if range_seconds else "/api/v1/query"),
                    params=params,
                )
                response.raise_for_status()
                data = response.json()
                if data.get("status") != "success":
                    raise ValueError("Query rejected")
                values[name] = data["data"]["result"]
            except (httpx.HTTPError, ValueError, KeyError):
                values[name] = []
                failures[name] = "Metric unavailable; inspect Prometheus target and query"

        # A labeled union returns every metric in one request on the healthy path.
        scoped_queries = {name: scoped(name, expression) for name, expression in QUERIES.items()}
        union = " or ".join(
            f'label_replace(({expression}), "nexora_metric", "{name}", "__name__", ".*")'
            for name, expression in scoped_queries.items()
        )
        await query("batch", union)
        if "batch" not in failures:
            combined = values.pop("batch")
            values.update({name: [] for name in QUERIES})
            for series in combined:
                name = series.get("metric", {}).get("nexora_metric")
                if name in values:
                    values[name].append(series)
        else:
            values.clear()
            failures.clear()
            await asyncio.gather(*(query(name, expression) for name, expression in scoped_queries.items()))
    from urllib.parse import urlencode

    grafana_url = settings().grafana_url
    if project_id is not None:
        grafana_url += ("&" if "?" in grafana_url else "?") + urlencode(
            {"var-namespace": settings().kube_namespace, "var-service": f"project-{project_id}-preview"}
        )
    return {
        "status": "partial" if failures else "connected",
        "metrics": values,
        "failures": failures,
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "grafana_url": grafana_url,
        "note": "Empty series mean no matching data; they are not zero values.",
        "scope": {
            "project_id": project_id,
            "namespace": settings().kube_namespace,
            "workload": f"project-{project_id}-preview" if project_id is not None else "namespace aggregate",
            "platform_metrics": ["backend_api_p95", "generation_p95", "backend_error_rate", "deployment_duration"],
        },
    }


@router.get("/api/monitoring")
async def metrics(project_id: int | None = None):
    return await collect(project_id=project_id)


@router.get("/api/monitoring/history")
async def metric_history(project_id: int | None = None):
    return await collect(1800, project_id)


@router.get("/api/monitoring/alerts")
async def alerts():
    from fastapi import HTTPException

    try:
        async with httpx.AsyncClient(timeout=8) as client:
            response = await client.get(settings().prometheus_url + "/api/v1/alerts")
            response.raise_for_status()
            payload = response.json()
            if payload.get("status") != "success":
                raise ValueError("Alert query rejected")
            return [
                {
                    "name": item.get("labels", {}).get("alertname"),
                    "state": item.get("state"),
                    "severity": item.get("labels", {}).get("severity"),
                    "summary": item.get("annotations", {}).get("summary"),
                    "active_at": item.get("activeAt"),
                }
                for item in payload["data"]["alerts"]
            ]
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        raise HTTPException(503, "Alert state unavailable; verify Prometheus rule evaluation") from exc
