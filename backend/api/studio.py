"""Read-only Studio evidence. No infrastructure installation or mutation from navigation."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Header

from backend.core.config import ROOT, settings
from backend.core.security import admin

def operator_access(request: Request, authorization: str = Header(default="")):
    admin(request, authorization)
    if request.state.role != "operator":
        raise HTTPException(403, "Operator access required")


router = APIRouter(prefix="/api/studio", tags=["Studio"], dependencies=[Depends(operator_access)])


@router.get("/knowledge")
def knowledge():
    files = []
    for path in sorted((ROOT / "knowledge_base").glob("*.md")):
        files.append({"name": path.name, "text": path.read_text()[:60000], "bytes": path.stat().st_size})
    return {"observed_at": datetime.now(timezone.utc).isoformat(), "runbooks": files,
            "retrieval": "LangChain retrieval with Chroma storage; diagnosis returns the retrieved citations",
            "index_status": "Not inspected; a file on disk does not prove it has been indexed"}


@router.get("/configuration")
def configuration():
    cfg = settings()
    # Explicit public-safe fields only: never serialize the settings object or credentials.
    names = ["kube_namespace", "validation_namespace", "ollama_model", "ollama_num_ctx", "ollama_num_predict",
             "generation_mode", "rollout_timeout", "healing_namespaces", "watchdog_enabled",
             "api_latency_target_seconds", "generation_target_seconds", "github_repository", "grafana_url"]
    return {"settings": {name: getattr(cfg, name, None) for name in names}, "credentials": "Not returned",
            "editing": "Managed by the existing deployment configuration; changes require reviewed infrastructure updates"}


@router.get("/integrations/{name}")
def integration(name: str):
    if name == "terraform":
        paths = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "deploy/terraform").glob("*.tf"))
        return {"status": "Configured" if paths else "Not configured", "files": paths, "configuration": [{"path": path, "source": (ROOT / path).read_text()[:60000]} for path in paths],
                "detail": "No Terraform plan/apply API is configured. Existing infrastructure uses reviewed deployment scripts."}
    if name == "nagios":
        # Do not mistake Prometheus or a filename for a functioning Nagios server.
        return {"status": "Not configured", "detail": "No Nagios integration is configured in this backend. Prometheus and Blackbox checks remain available in Monitoring."}
    # The deployed admission policy is a Kyverno ValidatingPolicy (policies.kyverno.io/v1), not a legacy
    # ClusterPolicy: reading clusterpolicies always returned an empty "Connected" list.
    resources = {"rollouts": ("argoproj.io", "v1alpha1", "nexora-delivery", "rollouts"),
                 "policies": ("policies.kyverno.io", "v1", None, "validatingpolicies")}
    if name not in resources:
        raise HTTPException(404, "Unknown integration")
    try:
        from backend.services.kubernetes_service import KubernetesService
        from kubernetes import client
        kube = KubernetesService()
        api = client.CustomObjectsApi(kube.api_client)
        group, version, namespace, plural = resources[name]
        if namespace:
            result = api.list_namespaced_custom_object(group, version, namespace, plural, _request_timeout=8)
        else:
            result = api.list_cluster_custom_object(group, version, plural, _request_timeout=8)
        items = [{"kind": r.get("kind"), "api_version": r.get("apiVersion"), "name": r.get("metadata", {}).get("name"), "namespace": r.get("metadata", {}).get("namespace"),
                  "generation": r.get("metadata", {}).get("generation"), "spec": r.get("spec", {}),
                  "status": r.get("status", {})} for r in result.get("items", [])]
        value = {"status": "Connected", "items": items, "observed_at": datetime.now(timezone.utc).isoformat(),
                 "detail": "Read-only observation. Resource ownership and existing operator approval are preserved."}
        if name == "policies":
            value["reports"] = policy_reports(api)
        return value
    except Exception as exc:
        code = getattr(exc, "status", None)
        return {"status": "Not configured" if code == 404 else "Unavailable", "items": [],
                "detail": "Kubernetes integration could not be read", "http_status": code,
                "error_type": type(exc).__name__}


def policy_reports(api):
    """Kyverno background-scan results (wgpolicyk8s.io PolicyReports) for existing resources: totals per
    result and every non-passing result. Admission already denies new violations; this shows what exists."""
    totals, violations = {"pass": 0, "fail": 0, "warn": 0, "error": 0, "skip": 0}, []
    try:
        reports = api.list_cluster_custom_object("wgpolicyk8s.io", "v1alpha2", "policyreports", _request_timeout=8)
    except Exception as exc:
        return {"status": "Unavailable", "error_type": type(exc).__name__, "totals": None, "violations": []}
    for report in reports.get("items", []):
        scope = report.get("scope") or {}
        for result in report.get("results") or []:
            outcome = result.get("result", "skip")
            totals[outcome] = totals.get(outcome, 0) + 1
            if outcome in {"fail", "warn", "error"}:
                violations.append({"result": outcome, "policy": result.get("policy"), "rule": result.get("rule"),
                                   "severity": result.get("severity"), "namespace": report["metadata"].get("namespace"),
                                   "resource": f"{scope.get('kind', '?')}/{scope.get('name', '?')}",
                                   "message": (result.get("message") or "")[:300]})
    return {"status": "Connected", "reports": len(reports.get("items", [])), "totals": totals,
            "violations": violations[:200]}
