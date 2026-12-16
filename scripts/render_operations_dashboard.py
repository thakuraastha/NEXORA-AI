"""Generate the NEXORA Operations Grafana dashboard (and its sidecar ConfigMap) from a panel list.

Every panel is a live Prometheus query over real metrics: node-exporter, kube-state-metrics, the
Blackbox Exporter, Argo CD/Rollouts and NEXORA's own instrumentation. Nothing is hard-coded.
Run `python -m scripts.render_operations_dashboard` after editing; a unit test checks both outputs.
"""
import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
JSON_OUT = ROOT / "monitoring/grafana/dashboards/operations.json"
YAML_OUT = ROOT / "kubernetes/monitoring/operations-dashboard.yaml"

# (row, title, kind, unit, [(query, legend)])
PANELS = [
    ("Infrastructure (VM)", "CPU used", "timeseries", "percent", [('100 - avg(rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100', "cpu")]),
    ("Infrastructure (VM)", "Memory used", "timeseries", "percent", [("(1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) * 100", "memory")]),
    ("Infrastructure (VM)", "Disk used (/)", "gauge", "percent", [('(1 - node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"}) * 100', "disk")]),
    ("Infrastructure (VM)", "Network throughput", "timeseries", "Bps", [
        ('sum(rate(node_network_receive_bytes_total{device!~"lo|veth.*|cni.*|flannel.*"}[5m]))', "receive"),
        ('sum(rate(node_network_transmit_bytes_total{device!~"lo|veth.*|cni.*|flannel.*"}[5m]))', "transmit")]),
    ("Kubernetes", "Container restarts (1 h)", "timeseries", "short", [("sum by (namespace) (increase(kube_pod_container_status_restarts_total[1h]))", "{{namespace}}")]),
    ("Kubernetes", "Pods not ready", "stat", "short", [('sum(kube_pod_status_ready{condition="false"})', "not ready")]),
    ("Kubernetes", "OOM-killed containers", "stat", "short", [('sum(kube_pod_container_status_last_terminated_reason{reason="OOMKilled"})', "oom")]),
    ("Kubernetes", "Memory by namespace", "timeseries", "bytes", [('sum by (namespace) (container_memory_working_set_bytes{container!=""})', "{{namespace}}")]),
    ("Availability and functional correctness", "Probe success", "table", "short", [("probe_success", "{{job}} {{instance}}")]),
    ("Availability and functional correctness", "Functional self-test (business logic)", "stat", "short", [('min(probe_success{probe_tier="functional"})', "self-test")]),
    ("Availability and functional correctness", "Probe latency", "timeseries", "s", [("probe_duration_seconds", "{{job}}")]),
    ("Availability and functional correctness", "TLS certificate days left", "stat", "d", [("(min(probe_ssl_earliest_cert_expiry) - time()) / 86400", "days")]),
    ("API and AI", "API p95 latency", "timeseries", "s", [("histogram_quantile(0.95, sum by (le) (rate(nexora_api_duration_seconds_bucket[5m])))", "p95")]),
    ("API and AI", "API error rate", "timeseries", "percentunit", [('sum(rate(nexora_api_requests_total{status=~"5.."}[5m])) / sum(rate(nexora_api_requests_total[5m]))', "5xx share")]),
    ("API and AI", "AI inference p95 latency", "timeseries", "s", [("histogram_quantile(0.95, sum by (le, outcome) (rate(nexora_model_duration_seconds_bucket[30m])))", "{{outcome}}")]),
    ("API and AI", "Generation and RAG outcomes (1 h)", "timeseries", "short", [('sum by (operation, outcome) (increase(nexora_operation_results_total{operation=~"generation_job|rag_retrieval|ollama_generation"}[1h]))', "{{operation}} {{outcome}}")]),
    ("API and AI", "RAG retrieval p95", "stat", "s", [('histogram_quantile(0.95, sum by (le) (rate(nexora_operation_duration_seconds_bucket{operation="rag_retrieval"}[1h])))', "p95")]),
    ("API and AI", "Generation queue depth", "timeseries", "short", [("max by (status) (nexora_generation_queue_depth)", "{{status}}")]),
    ("API and AI", "Runtime validation results (1 h)", "timeseries", "short", [("sum by (result, stage) (increase(nexora_runtime_validation_total[1h]))", "{{result}} at {{stage}}")]),
    ("CI/CD and delivery", "CI success ratio (last 30 runs)", "stat", "percentunit", [("nexora_ci_success_ratio", "success")]),
    ("CI/CD and delivery", "CI mean duration", "stat", "s", [("nexora_ci_mean_duration_seconds", "duration")]),
    ("CI/CD and delivery", "CI runs by conclusion", "bargauge", "short", [("nexora_ci_recent_runs", "{{conclusion}}")]),
    ("CI/CD and delivery", "GitOps sync status", "table", "short", [("argocd_app_info", "{{name}} {{sync_status}} {{health_status}}")]),
    ("Watchdog and incidents", "Watchdog checks (1 = ok)", "table", "short", [("nexora_watchdog_check_ok", "{{check}}")]),
    ("Watchdog and incidents", "Seconds since last watchdog cycle", "stat", "s", [("time() - nexora_watchdog_last_cycle_timestamp", "age")]),
    ("Watchdog and incidents", "Heartbeat age", "table", "s", [("nexora_heartbeat_age_seconds", "{{name}}")]),
    ("Watchdog and incidents", "Open circuits", "stat", "short", [("sum(nexora_circuit_open)", "open")]),
    ("Watchdog and incidents", "Firing alerts by severity", "bargauge", "short", [('count by (severity) (ALERTS{alertstate="firing"})', "{{severity}}")]),
    ("Watchdog and incidents", "Recovery attempts (24 h)", "table", "short", [("sum by (check, level, outcome) (increase(nexora_watchdog_recoveries_total[24h]))", "{{check}} L{{level}} {{outcome}}")]),
    ("Watchdog and incidents", "Open / escalated events", "stat", "short", [("nexora_open_operational_events", "open"), ("nexora_escalated_events", "escalated")]),
    ("Recovery performance", "MTTD", "stat", "s", [("nexora_mttd_seconds", "MTTD")]),
    ("Recovery performance", "MTTR", "stat", "s", [("nexora_mttr_seconds", "MTTR")]),
    ("Recovery performance", "Self-healing MTTR (detection to verified heal)", "stat", "s", [("nexora_healing_mttr_seconds", "heal")]),
    ("Recovery performance", "Self-healing success ratio", "stat", "percentunit", [("nexora_healing_success_ratio", "healed")]),
    ("Recovery performance", "Self-healing outcomes", "bargauge", "short", [("sum by (outcome) (nexora_healing_outcomes_total)", "{{outcome}}")]),
    ("Backups and storage", "Hours since last verified backup", "stat", "h", [('nexora_heartbeat_age_seconds{name="backup"} / 3600', "backup")]),
    ("Backups and storage", "Last backup size", "stat", "bytes", [("nexora_backup_bytes", "{{part}}")]),
    ("Backups and storage", "Free disk", "stat", "bytes", [('node_filesystem_avail_bytes{mountpoint="/"}', "free")]),
]


def build():
    panels, y, row, x, pid = [], 0, None, 0, 1
    for row_title, title, kind, unit, targets in PANELS:
        if row_title != row:
            if row is not None:
                y += 8
            panels.append({"type": "row", "title": row_title, "id": pid, "gridPos": {"h": 1, "w": 24, "x": 0, "y": y},
                           "collapsed": False, "panels": []})
            pid, y, x, row = pid + 1, y + 1, 0, row_title
        if x >= 24:
            x, y = 0, y + 8
        panels.append({"id": pid, "type": kind, "title": title, "gridPos": {"h": 8, "w": 6, "x": x, "y": y},
                       "datasource": {"type": "prometheus", "uid": "${datasource}"},
                       "fieldConfig": {"defaults": {"unit": unit}, "overrides": []}, "options": {},
                       "targets": [{"refId": chr(65 + i), "expr": q, "legendFormat": legend,
                                    "datasource": {"type": "prometheus", "uid": "${datasource}"},
                                    **({"instant": True, "format": "table"} if kind == "table" else {})}
                                   for i, (q, legend) in enumerate(targets)]})
        pid, x = pid + 1, x + 6
    return {"uid": "nexora-operations", "title": "NEXORA Operations — Watchdog, Incidents and Recovery", "schemaVersion": 39,
            "version": 1, "refresh": "30s", "time": {"from": "now-6h", "to": "now"}, "tags": ["nexora", "operations"],
            "templating": {"list": [{"name": "datasource", "type": "datasource", "query": "prometheus", "label": "Data source"}]},
            "panels": panels}


def render():
    dashboard = build()
    JSON_OUT.write_text(json.dumps(dashboard, indent=2) + "\n")
    configmap = {"apiVersion": "v1", "kind": "ConfigMap",
                 "metadata": {"name": "nexora-operations-dashboard", "namespace": "monitoring", "labels": {"grafana_dashboard": "1"},
                              "annotations": {"nexora.ai/generated-from": "scripts/render_operations_dashboard.py"}},
                 "data": {"operations.json": json.dumps(dashboard, indent=2) + "\n"}}
    YAML_OUT.write_text(yaml.safe_dump(configmap, sort_keys=False, width=120))


if __name__ == "__main__":
    render()
    print(f"{len(PANELS)} panels -> {JSON_OUT.relative_to(ROOT)}, {YAML_OUT.relative_to(ROOT)}")
