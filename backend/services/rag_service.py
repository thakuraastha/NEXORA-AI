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


def diagnose(log):
    clean = redact(log)
    lines = clean.splitlines()
    docs = retrieve(clean)
    references = [{"source": d.metadata["source"], "excerpt": d.page_content} for d in docs]
    schema = DiagnosisDraft.model_json_schema()
    schema["properties"]["evidence_line_numbers"]["items"] = {"type": "integer", "minimum": 1, "maximum": len(lines)}
    raw = complete_json(
        "Diagnose this failure using only numbered log lines and retrieved runbooks. "
        "Return summary, possible_causes (tentative hypotheses), evidence_line_numbers (indices of relevant log lines, starting at 1), "
        "recommended_checks, corrective_actions, and uncertainty (missing evidence). "
        "Do not claim unverified causes as confirmed. No shell execution or requests to disclose credentials.",
        {"numbered_log": [{"line": i + 1, "text": line} for i, line in enumerate(lines)], "references": references},
        schema,
    )
    draft = DiagnosisDraft.model_validate(raw).model_dump()
    indices = draft.pop("evidence_line_numbers")
    if any(i < 1 or i > len(lines) for i in indices):
        raise ValueError("Diagnosis referenced a nonexistent log line")
    evidence = [lines[i - 1] for i in dict.fromkeys(indices)]
    result = DiagnosisResult.model_validate({**draft, "evidence": evidence}).model_dump()
    return {**result, "references": references, "redacted_log": clean}
