"""Incident severity from evidence (F1-5), the same rules for every source that opens an incident.

The severity is computed, not copied: an alert's or watchdog check's declared severity is one input among the
measured impact (Ready replicas, crash loops, the business check's answer, blackbox probes, latency, throttling),
the failure signatures of the diagnosis, and the environment the workload runs in. Every level comes with the
evidence that set it, stored on the incident as severity_reason.

* critical - user-facing outage (no Ready replica, blackbox probe failing), a failed business check (server error
  or wrong answer), a crash loop, or a production workload with any replica not Ready.
* warning - degraded: latency over the business check's limit, CPU throttling, memory near the limit, some
  replicas not Ready outside production; also the default when only the failure signal itself is known.
* info - a quality gate rejecting a change on a feature branch (the gate did its job).
Staging and lab namespaces (chaos experiments, validation clones) lower the result by one level.
"""
import re

from backend.core.config import settings

LEVELS = ("info", "warning", "critical")
RANK = {level: index for index, level in enumerate(LEVELS)}
CRASH_WAITING = {"CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull", "CreateContainerConfigError",
                 "CreateContainerError", "RunContainerError", "InvalidImageName"}
# Diagnosis signatures with a known impact (rag_service.SIGNATURES names).
SIGNAL_LEVELS = {
    "functional_error": ("critical", "the business check answers with a server error"),
    "functional_mismatch": ("critical", "the business check returns a wrong result"),
    "crash_loop": ("critical", "containers keep exiting (crash loop)"),
    "slow_response": ("warning", "degraded latency: the business check got no answer in time"),
    "cpu_throttled": ("warning", "CPU throttling"),
}
# Watchdog checks whose impact is known regardless of the severity the check declares.
KIND_LEVELS = {
    "selftest_failed": ("critical", "NEXORA's functional self-test (its business check) failed"),
    "model_output_loop": ("warning", "AI output degraded; deterministic diagnosis carries on"),
    "model_output_malformed": ("warning", "AI output degraded; deterministic diagnosis carries on"),
}
# Alerts whose rule measures the impact itself (kubernetes/monitoring, kubernetes/chaos): (level, reason, user-facing).
ALERT_LEVELS = {
    "NexoraEndpointDown": ("critical", "blackbox probe: the endpoint is down", True),
    "NexoraUnavailable": ("critical", "no available replica reported", True),
    "NexoraFunctionalCheckFailing": ("critical", "the synthetic business check is failing", True),
    "NexoraLabAppIncorrect": ("critical", "the business check returns a wrong answer", True),
    "NexoraHealingCrashLoop": ("critical", "containers cannot start or keep crashing", False),
    "NexoraHealingUnavailable": ("warning", "replicas unavailable", True),
    "NexoraHighLatency": ("warning", "degraded latency", False),
    "NexoraApiHighP95": ("warning", "degraded latency", False),
    "NexoraHealingCPUThrottled": ("warning", "CPU throttling", False),
}
CI_KINDS = {"ci_failed", "ci_stuck", "ci_step"}
# STB-5 categories of scripts/ci/run.py: a gate's verdict, or CI infrastructure that failed before any verdict.
CI_QUALITY_GATE = {"test_failure", "security_gate"}
CI_INFRASTRUCTURE = {"resource_exhaustion", "architecture", "authentication", "network", "timeout", "cancelled"}
CPU_THROTTLED = 0.25
MEMORY_NEAR_LIMIT = 0.9


def environment(namespace):
    """production | staging | lab | "" (unknown) for a namespace, from the configured namespaces and the name."""
    cfg = settings()
    name = (namespace or "").strip().lower()
    if not name:
        return ""
    if name == cfg.kube_namespace or re.search(r"(^|-)(prod|production)($|-)", name):
        return "production"
    if name == cfg.staging_namespace or re.search(r"(^|-)(staging|stage|preview|dev|test|qa)($|-)", name):
        return "staging"
    if name == cfg.validation_namespace or re.search(r"(^|-)(chaos|lab|sandbox|validation)($|-)", name):
        return "lab"
    return ""


def classify(*, namespace=None, labels=(), pods=None, business_check=None, signals=None, metrics=None, kind=None,
             branch=None, ci_category=None, alert=None):
    """{"severity", "reason", "environment"} from the evidence given; every argument is optional.

    labels: [(source, level)] declared by whoever reported the failure (an alert's severity label, a watchdog
    check's severity); they count as evidence, never as the only word when measurements say otherwise.
    alert: the alert name, when its rule itself measures the impact (ALERT_LEVELS)."""
    found = []  # (level, reason, user_facing)
    if alert in ALERT_LEVELS:
        level, reason, user_facing = ALERT_LEVELS[alert]
        found.append((level, f"{alert}: {reason}", user_facing))
    pods = pods or []
    if pods:
        unready = [p for p in pods if not p.get("ready")]
        crashing = sorted({f"{p.get('waiting_reason')} on {p.get('pod')}" for p in pods
                           if p.get("waiting_reason") in CRASH_WAITING})
        if not any(p.get("ready") for p in pods):
            found.append(("critical", f"no Ready replica: user-facing outage ({len(pods)} container(s) not Ready)", True))
        elif unready:
            found.append(("warning", f"{len(unready)} of {len(pods)} container(s) not Ready (degraded capacity)", True))
        if crashing:
            found.append(("critical", "crash loop (" + ", ".join(crashing[:3]) + ")", False))
    if business_check and not business_check.get("matches"):
        if business_check.get("error") == "timed out":
            found.append(("warning", f"degraded latency: business check /{business_check.get('path')} had no answer within "
                                     f"{business_check.get('seconds')} s", False))
        elif business_check.get("status") == 200:
            found.append(("critical", f"business check /{business_check.get('path')} returned a wrong answer", True))
        else:
            found.append(("critical", f"business check /{business_check.get('path')} failed "
                                      f"(HTTP {business_check.get('status')})", True))
    metrics = metrics or {}
    if metrics.get("probe_success") == 0:
        found.append(("critical", "blackbox probe of the endpoint is failing (endpoint down)", True))
    throttled, memory = metrics.get("cpu_throttled_ratio"), metrics.get("memory_limit_ratio")
    if isinstance(throttled, (int, float)) and throttled >= CPU_THROTTLED:
        found.append(("warning", f"CPU throttled in {round(throttled * 100)}% of periods", False))
    if isinstance(memory, (int, float)) and memory >= MEMORY_NEAR_LIMIT:
        found.append(("warning", f"memory at {round(memory * 100)}% of the container limit", False))
    for name in signals or {}:
        if name in SIGNAL_LEVELS:
            level, reason = SIGNAL_LEVELS[name]
            found.append((level, reason, level == "critical" and name.startswith("functional")))
    if kind in CI_KINDS:
        found.append(ci_level(kind, branch, ci_category))
    else:
        if kind in KIND_LEVELS:
            level, reason = KIND_LEVELS[kind]
            found.append((level, reason, False))
        for source, level in labels:
            if level in RANK:
                found.append((level, f"{source} {level}", False))
    if not found:
        found.append(("warning", "no impact evidence beyond the failure signal itself (default)", False))
    level = max((item[0] for item in found), key=RANK.get)
    reasons = [reason for item_level, reason, _ in found if item_level == level]
    others = [reason for item_level, reason, _ in found if item_level != level]
    text = f"{level}: " + "; ".join(dict.fromkeys(reasons))
    if others:
        text += ". Also considered: " + "; ".join(dict.fromkeys(others))
    env = environment(namespace)
    user_facing = any(item[2] for item in found)
    if env == "production" and level == "warning" and user_facing:
        level = "critical"
        text += f". Production namespace {namespace} with user-facing impact: raised to critical"
    elif env in {"staging", "lab"} and level != "info":
        lowered = LEVELS[RANK[level] - 1]
        text += f". {env.capitalize()} namespace {namespace}: lowered from {level} to {lowered}"
        level = lowered
    return {"severity": level, "reason": text[:1000], "environment": env}


def ci_level(kind, branch, category):
    """CI failures: what failed (gate verdict or infrastructure) and where (main blocks every release)."""
    main = branch in {None, "", "main", "master"}
    where = "main is not releasable" if branch in {"main", "master"} else (
        f"only branch {branch} is blocked" if branch else "branch unknown")
    if kind == "ci_stuck":
        return "warning", f"CI run stuck past its deadline ({where})", False
    if category in CI_INFRASTRUCTURE:
        return "warning", f"CI infrastructure failure ({category}); every change is affected ({where})", False
    if main:
        return "warning", f"CI failed ({category or 'unclassified'}); {where}", False
    if category in CI_QUALITY_GATE:
        return "info", f"a quality gate rejected the change ({category}); {where}", False
    return "info", f"CI failed ({category or 'unclassified'}); {where}", False


def ci_record(log):
    """The STB-5 record scripts/ci/run.py puts on the first line of a CI failure log, or None."""
    import json

    first = (log or "").lstrip().split("\n", 1)[0]
    try:
        record = json.loads(first)
    except ValueError:
        return None
    if isinstance(record, dict) and record.get("schema_version") and record.get("step") and "category" in record:
        return record
    return None


def assess(db, incident, **evidence):
    """Classify and store severity and its reason on the incident; returns the classification."""
    from backend.services import incident_service

    result = classify(**evidence)
    incident_service.enrich(db, incident, severity=result["severity"], severity_reason=result["reason"])
    return result
