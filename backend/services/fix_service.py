import ast
import difflib
from pydantic import BaseModel, Field
from backend.core.security import editable_path, content_hash, redact
from backend.services.llm_service import complete_json


class Proposal(BaseModel):
    after: str = Field(max_length=100000)
    explanation: str = Field(min_length=1, max_length=5000)
    verification: list[str] = Field(min_length=1, max_length=10)


def suggest(log, path, before, diagnosis):
    editable_path(path)
    raw = complete_json(
        "Propose a minimal reviewed fix to this one approved file. Return after (complete file text), explanation (string), verification (list of checks for the isolated CI runner). Preserve unrelated code. Do not modify infrastructure. For dependencies do not invent versions; describe required compatibility checks if evidence is insufficient.",
        {"error": redact(log), "file_path": path, "before": before, "diagnosis": diagnosis},
        Proposal.model_json_schema(),
    )
    result = Proposal.model_validate(raw).model_dump()
    if path.endswith(".py"):
        ast.parse(result["after"])
    result.update(
        {
            "file_path": path,
            "before": before,
            "diff": "".join(
                difflib.unified_diff(
                    before.splitlines(keepends=True),
                    result["after"].splitlines(keepends=True),
                    fromfile=path,
                    tofile=path,
                )
            ),
        }
    )
    result["content_hash"] = content_hash({path: result["after"]})
    return result
