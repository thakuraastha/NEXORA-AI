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


def diagnose(log, past_incidents=()):
    """past_incidents: similar earlier failures from incident memory, with their verified outcomes."""
    clean = redact(log)
    lines = clean.splitlines()
    docs = retrieve(retrieval_query(clean))
    references = [{"source": d.metadata["source"], "excerpt": d.page_content} for d in docs]
    schema = DiagnosisDraft.model_json_schema()
    schema["properties"]["evidence_line_numbers"]["items"] = {"type": "integer", "minimum": 1, "maximum": len(lines)}
    raw = complete_json(
        "Diagnose this failure using only numbered log lines and retrieved runbooks. "
        "Return summary, possible_causes (tentative hypotheses), evidence_line_numbers (indices of relevant log lines, starting at 1), "
        "recommended_checks, corrective_actions, and uncertainty (missing evidence). "
        "Do not claim unverified causes as confirmed. No shell execution or requests to disclose credentials. "
        "past_incidents are earlier failures with similar signals and their verified outcomes: prefer corrective "
        "actions that were validated and deployed, avoid ones that failed validation or were rolled back, and "
        "treat them as hints that this log's evidence must still support.",
        {
            "numbered_log": [{"line": i + 1, "text": lines[i]} for i in evidence_indices(lines)],
            "omitted_line_count": max(0, len(lines) - MAX_EVIDENCE_LINES),
            "references": references,
            "past_incidents": [
                {k: item[k] for k in ("summary", "root_cause", "fix", "outcome", "occurrences")} for item in past_incidents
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
    return {**result, "references": references, "similar_incidents": list(past_incidents), "redacted_log": clean}
