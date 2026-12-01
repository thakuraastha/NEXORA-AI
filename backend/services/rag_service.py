import re
from pydantic import BaseModel, Field
from backend.core.security import redact
from backend.services.llm_service import complete_json
from rag.retriever import retrieve


class DiagnosisResult(BaseModel):
    summary: str = Field(min_length=1, max_length=3000)
    possible_causes: list[str] = Field(min_length=1, max_length=10)
    evidence: list[str] = Field(max_length=10)
    recommended_checks: list[str] = Field(min_length=1, max_length=12)
    corrective_actions: list[str] = Field(min_length=1, max_length=12)
    uncertainty: str = Field(min_length=1, max_length=3000)


class DiagnosisDraft(BaseModel):
    summary: str = Field(min_length=1, max_length=3000)
    possible_causes: list[str] = Field(min_length=1, max_length=10)
    evidence_line_numbers: list[int] = Field(max_length=10)
    recommended_checks: list[str] = Field(min_length=1, max_length=12)
    corrective_actions: list[str] = Field(min_length=1, max_length=12)
    uncertainty: str = Field(min_length=1, max_length=3000)


SIGNAL = re.compile(
    r"error|exception|traceback|failed|failure|fatal|panic|back-?off|crashloop|oomkilled|evicted|"
    r"timeout|timed out|deadline exceeded|denied|forbidden|refused|unavailable|unhealthy|"
    r"CVE-\d|vulnerability|no space left|exec format|gitleaks|bandit",
    re.I,
)
# all-MiniLM-L6-v2 truncates at 256 word pieces (~1000 characters of log text).
QUERY_CHARACTERS = 1000
TAIL_LINES = 40
SIGNAL_TAIL_LINES = 3
MAX_EVIDENCE_LINES = 400
DIAGNOSIS_OUTPUT_TOKENS = 2048


def warm_retrieval():
    """Load the embedding model and runbook index once, off the request path."""
    import logging

    try:
        from rag.retriever import store

        store().similarity_search("CrashLoopBackOff ModuleNotFoundError", k=1)
        logging.getLogger("nexora.rag").info("Retrieval warmed up")
    except Exception as exc:  # the first diagnosis will load it instead
        logging.getLogger("nexora.rag").info("Retrieval warm-up skipped: %s", type(exc).__name__)


def signal_blocks(lines):
    """Index groups for failure evidence; a Python traceback stays together with its exception line."""
    blocks, i = [], 0
    while i < len(lines):
        if lines[i].startswith("Traceback"):
            end = i + 1
            while end < len(lines) and lines[end][:1] in {" ", "\t"}:
                end += 1
            blocks.append(list(range(i, min(end + 1, len(lines)))))
            i = end + 1
            continue
        if SIGNAL.search(lines[i]):
            blocks.append([i])
        i += 1
    return blocks


def retrieval_query(log, limit=QUERY_CHARACTERS):
    """Latest failure evidence first, then the log tail, deduplicated and within the encoder limit."""
    lines = log.splitlines()
    blocks = signal_blocks(lines)
    ordered = []
    for block in reversed(blocks):
        # Lead with the exception line, then its frames and immediate neighbours.
        ordered += [block[-1], *block[:-1]]
        ordered += [i for i in (block[0] - 1, block[-1] + 1) if 0 <= i < len(lines)]
    # Mean-pooled embeddings dilute signals; use only a short tail when failures were found.
    tail = SIGNAL_TAIL_LINES if blocks else TAIL_LINES
    ordered += list(reversed(range(max(0, len(lines) - tail), len(lines))))
    selected, seen, size = [], set(), 0
    for index in ordered:
        text = lines[index].strip()
        if not text or text in seen or size + len(text) + (1 if selected else 0) > limit:
            continue
        seen.add(text)
        size += len(text) + (1 if selected else 0)
        selected.append(text)
    return "\n".join(selected)


def evidence_indices(lines, limit=MAX_EVIDENCE_LINES):
    """Original line indices sent to the model: all of a short log, else failure blocks plus the tail."""
    if len(lines) <= limit:
        return list(range(len(lines)))
    keep = set(range(len(lines) - limit // 2, len(lines)))
    for block in reversed(signal_blocks(lines)):
        if len(keep) + len(block) > limit:
            break
        keep.update(block)
    return sorted(keep)


# Deterministic failure signatures: name, pattern, summary, corrective action, specific?
# Specific signatures name a cause outright (confirmed when present); generic ones only localize it.
SIGNATURES = [
    ("oom_killed", r"OOMKilled|exit code:? 137|out of memory|MemoryError", "Container killed for exceeding its memory limit",
     "Raise the container memory limit or reduce the workload's memory use", True),
    ("image_pull", r"ImagePullBackOff|ErrImagePull|manifest unknown|pull access denied", "Container image cannot be pulled",
     "Restore the last image digest that pulled successfully, or fix the image reference and registry access", True),
    ("missing_module", r"ModuleNotFoundError: No module named \S+", "Application imports a module that is not installed",
     "Remove the import or add the dependency to the locked requirements", True),
    ("undefined_name", r"NameError: name \S+ is not defined", "Application uses an undefined name",
     "Import or define the missing name", True),
    ("syntax_error", r"SyntaxError", "Application source has a syntax error", "Fix the syntax error", True),
    ("config_error", r"CreateContainerConfigError|(secret|configmap) \S+ not found", "Container configuration references a missing Secret or ConfigMap",
     "Create the referenced object or correct the reference", True),
    ("invalid_env", r"KeyError:? ?'[A-Z][A-Z0-9_]{2,}'|environment variable \S+ (is )?(not set|missing|invalid)|"
                    r"invalid literal .{0,60}(environ|getenv)", "A required environment variable is missing or invalid",
     "Restore the previous environment (see the rollout change) or set the variable to a valid value", True),
    ("db_connectivity", r"OperationalError|could not connect to (the )?(database )?server|database is locked|psycopg\S*\.|"
                        r"sqlalchemy\.exc\.|Can't connect to MySQL", "The application cannot reach or use its database",
     "Check the database Service endpoints, the credentials Secret and the network policy", True),
    ("disk_full", r"no space left on device", "Storage is exhausted", "Free disk space or enlarge the volume", True),
    ("cpu_throttled", r"CPU throttling: \d+% of CPU periods", "The container is throttled by its CPU limit",
     "Raise the CPU limit within the namespace quota, or reduce the workload's CPU demand", True),
    ("functional_error", r"business check GET \S+: HTTP 5\d\d", "The application answers its declared business check with a server error",
     "Restore the last verified release and inspect the change made by the latest rollout", True),
    ("functional_mismatch", r"business check .*returned an unexpected answer",
     "The application returns an incorrect business result while its containers are running",
     "Restore the last verified release and review the change made by the latest rollout", True),
    ("slow_response", r"business check GET \S+: .*no answer within [\d.]+ s",
     "The application responds too slowly: its declared business check got no answer within the time limit",
     "Restore the last verified release and compare the latency introduced by the latest rollout", True),
    # The kubelet's own event: the probe reached the container and got 404, so it asks for a path the application
    # does not serve (a misconfigured probe), not an application that is down or slow.
    ("probe_path_missing", r"(Readiness|Liveness|Startup) probe failed: HTTP probe failed with statuscode: 404",
     "Health probes request a path the application does not serve (HTTP 404)",
     "Restore the probe configuration of the last verified release, or point the probe at the served health path", True),
    ("crash_loop", r"CrashLoopBackOff|Back-off restarting failed container", "Container keeps exiting during start-up",
     "Read the previous container's last log lines for the exception that stops it", False),
    ("unavailable", r"\b503\b|Service Unavailable|connection refused|ECONNREFUSED", "A dependency is refusing or failing requests",
     "Check the dependency's readiness and Service endpoints", False),
    ("timeout", r"timed out|deadline exceeded|\bTimeout", "An operation exceeded its time limit",
     "Check the slow dependency and its latency before raising the limit", False),
    ("probe_failed", r"(Readiness|Liveness|Startup) probe failed", "Health probes are failing",
     "Compare the probe endpoint's response with its expected status", False),
    ("recent_change", r"Pod template changed in revision \d+", "The failure follows a change made by the latest rollout",
     "Compare the change with the last verified release; roll back if it introduced the failure", False),
]


def signals(lines, exclude=()):
    """Deterministic signatures present in the log, with the first matching line for each.
    exclude: signature names a research baseline (C, D) predates; they are never reported."""
    found = {}
    for name, pattern, *_ in SIGNATURES:
        if name in exclude:
            continue
        for line in lines:
            if re.search(pattern, line, re.I):
                found[name] = line.strip()[:300]
                break
    return found


def grade(result, found, engine):
    """confirmed: a specific deterministic signature corroborates the cause; probable: the diagnosis
    cites real log lines or a generic signature; insufficient_evidence: neither."""
    specific = {name for name, *_rest, is_specific in SIGNATURES if is_specific} & set(found)
    # The headline must name the measured cause: a wrong summary with the right cause buried in the
    # list of possibilities is not a confirmed diagnosis (observed live on 1 Dec for wrong output).
    text = result.get("summary", "").lower()
    keywords = {"oom_killed": ("memory", "oom"), "image_pull": ("image", "pull"), "missing_module": ("module", "import"),
                "undefined_name": ("name", "undefined", "defined"), "syntax_error": ("syntax",),
                "config_error": ("secret", "configmap", "config"), "disk_full": ("disk", "space", "storage"),
                "invalid_env": ("environment", "env", "variable"), "db_connectivity": ("database", "db ", "connect"),
                "cpu_throttled": ("cpu", "throttl"), "functional_error": ("server error", "5xx", "503", "unavailable"),
                "functional_mismatch": ("incorrect", "wrong", "unexpected", "business", "result", "output", "answer"),
                "slow_response": ("slow", "latency", "timed out", "timeout", "too long", "no answer"),
                "probe_path_missing": ("probe", "health check", "readiness", "liveness", "404")}
    if specific and (engine == "deterministic" or any(k in text for name in specific for k in keywords[name])):
        return "confirmed"
    if result.get("evidence") or found:
        return "probable"
    return "insufficient_evidence"


def deterministic_diagnosis(log, reason="", exclude=()):
    """Rule-based diagnosis from the evidence alone; used whenever the model or retrieval is unavailable."""
    clean = redact(log)
    lines = clean.splitlines()
    found = signals(lines, exclude)
    by_name = {name: (summary, action) for name, _, summary, action, _ in SIGNATURES}
    ordered = [n for n, *_ in SIGNATURES if n in found]
    if ordered:
        summary = by_name[ordered[0]][0]
        causes = [by_name[n][0] + f" (evidence: {found[n][:160]})" for n in ordered][:10]
        actions = [by_name[n][1] for n in ordered][:12]
    else:
        summary = "No known failure signature in the provided evidence"
        causes = ["Insufficient evidence for a root cause"]
        actions = ["Collect the failing container's previous logs, pod events and recent changes"]
    result = DiagnosisResult.model_validate({
        "summary": summary, "possible_causes": causes, "evidence": list(dict.fromkeys(found.values()))[:10],
        "recommended_checks": ["Confirm the signature in the latest pod events and container logs"],
        "corrective_actions": actions,
        "uncertainty": "Deterministic signature matching only; no model reasoning was applied" + (f" ({reason})" if reason else ""),
    }).model_dump()
    return {**result, "engine": "deterministic", "headline_source": "rules", "signals": found, "confidence": grade(result, found, "deterministic"),
            "references": [], "redacted_log": clean}


def baseline_features(baseline):
    from backend.services import research

    features = research.profile(baseline)
    exclude = () if features["later_signatures"] else research.LATER_SIGNATURES
    return features, exclude


def diagnose(log, past_incidents=(), baseline="E"):
    """Model diagnosis grounded in runbooks and incident memory; deterministic when either is down.
    baseline: the research configuration (services.research); E is the complete NEXORA."""
    features, exclude = baseline_features(baseline)
    if not features["memory"]:
        past_incidents = ()
    try:
        return model_diagnosis(log, past_incidents, baseline)
    except Exception as exc:  # model, circuit, retrieval or schema failure: never leave the operator blind
        import logging

        logging.getLogger("nexora.rag").warning("Model diagnosis unavailable, using deterministic rules: %s", type(exc).__name__)
        result = deterministic_diagnosis(log, reason=f"model diagnosis unavailable: {type(exc).__name__}", exclude=exclude)
        return {**result, "similar_incidents": list(past_incidents), "research_baseline": baseline}


def model_diagnosis(log, past_incidents=(), baseline="E"):
    """past_incidents: similar earlier failures from incident memory, with their verified outcomes."""
    from backend.core.telemetry import operation

    features, exclude = baseline_features(baseline)
    if not features["memory"]:
        past_incidents = ()  # C: no incident memory reaches the model
    clean = redact(log)
    lines = clean.splitlines()
    docs = []
    if features["runbooks"]:
        with operation("rag_retrieval"):
            docs = retrieve(retrieval_query(clean))
    references = [{"source": d.metadata["source"], "excerpt": d.page_content} for d in docs]
    schema = DiagnosisDraft.model_json_schema()
    schema["properties"]["evidence_line_numbers"]["items"] = {"type": "integer", "minimum": 1, "maximum": len(lines)}
    raw = complete_json(
        "Diagnose this failure using only numbered log lines and retrieved runbooks. Lines beginning with "
        "'business check', 'metrics (Prometheus)', 'CPU throttling', 'memory at' and 'Pod template changed' are "
        "measurements made by the platform, not application output. "
        "Return summary, possible_causes (tentative hypotheses), evidence_line_numbers (indices of relevant log lines, starting at 1), "
        "recommended_checks, corrective_actions, and uncertainty (missing evidence). "
        "Do not claim unverified causes as confirmed. No shell execution or requests to disclose credentials. "
        "trusted_past_incidents are earlier failures with similar signals whose fixes were validated, deployed and "
        "verified: prefer their corrective actions. unverified_past_incidents are history only; never recommend "
        "their fixes as proven. Treat both as hints that this log's evidence must still support.",
        {
            "numbered_log": [{"line": i + 1, "text": lines[i]} for i in evidence_indices(lines)],
            "omitted_line_count": max(0, len(lines) - MAX_EVIDENCE_LINES),
            "references": references,
            # Only verified recovery outcomes are trusted remediation knowledge.
            "trusted_past_incidents": [
                {k: item[k] for k in ("summary", "root_cause", "fix", "outcome", "occurrences")}
                for item in past_incidents if item.get("trusted")
            ],
            "unverified_past_incidents": [
                {k: item[k] for k in ("summary", "root_cause", "outcome")} for item in past_incidents if not item.get("trusted")
            ],
        },
        schema,
        output_tokens=DIAGNOSIS_OUTPUT_TOKENS,
    )
    draft = DiagnosisDraft.model_validate(raw).model_dump()
    indices = draft.pop("evidence_line_numbers")
    if any(i < 1 or i > len(lines) for i in indices):
        raise ValueError("Diagnosis referenced a nonexistent log line")
    evidence = [lines[i - 1] for i in dict.fromkeys(indices)]
    result = DiagnosisResult.model_validate({**draft, "evidence": evidence}).model_dump()
    found = signals(lines, exclude)
    confidence = grade(result, found, "model")
    by_name = {name: summary for name, _, summary, _, is_specific in SIGNATURES if is_specific}
    missed = [by_name[n] for n, *_ in SIGNATURES if n in found and n in by_name] if confidence != "confirmed" else []
    if not features["measured_headline"]:
        missed = []  # C, D: the model's headline stands, as before the measured-cause override existed
    headline_source = "model"
    if missed:
        # A specific cause the platform measured outranks a model headline that does not name it (live 1 Dec:
        # slow responses headlined "repeated restarts" 2 of 2 times with the timeout in the evidence). The
        # model's reading is kept, labelled, as the first possible cause; nothing it said is dropped.
        result["possible_causes"] = ([f"AI's reading: {result['summary']}"] + result.get("possible_causes", []))[:10]
        result["summary"] = missed[0]
        headline_source = "measurement"
        result["uncertainty"] = (result.get("uncertainty", "") + " The headline is the measured cause; the model's "
                                 "headline did not name it (not named by the model): " + "; ".join(missed) + ".").strip()
        confidence = grade(result, found, "model")
    return {**result, "engine": "model", "headline_source": headline_source, "signals": found,
            "confidence": confidence, "deterministic_findings": missed, "references": references,
            "similar_incidents": list(past_incidents), "redacted_log": clean, "research_baseline": baseline}
