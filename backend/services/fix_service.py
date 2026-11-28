import ast
import difflib
from pydantic import BaseModel, Field
from backend.core.security import editable_path, content_hash, redact
from backend.services.llm_service import complete_json


class Proposal(BaseModel):
    after: str = Field(max_length=100000)
    explanation: str = Field(min_length=1, max_length=5000)
    verification: list[str] = Field(min_length=1, max_length=10)


class Edit(BaseModel):
    # Small bounds are enforced while decoding: an edit is a few lines, not a rewrite.
    find: str = Field(min_length=1, max_length=400)
    replace: str = Field(max_length=1500)


class EditProposal(BaseModel):
    edits: list[Edit] = Field(min_length=1, max_length=5)
    explanation: str = Field(min_length=1, max_length=5000)
    verification: list[str] = Field(min_length=1, max_length=10)


def apply_edits(before, edits):
    """Apply find/replace edits; each target must occur exactly once in the current text."""
    text = before
    for edit in edits:
        if text.count(edit["find"]) != 1:
            raise ValueError("Edit target is not unique in the file")
        text = text.replace(edit["find"], edit["replace"], 1)
    if text == before:
        raise ValueError("Edits did not change the file")
    return text


def suggest_edits(log, path, before, diagnosis):
    """Fast path: the model writes only the changed lines, NEXORA rebuilds the file."""
    raw = complete_json(
        "Propose a minimal reviewed fix to this one approved file as edits. Return edits (list of {find, replace}): "
        "find is 1 to 3 consecutive lines copied exactly from the current file, unique in it; replace is what those "
        "lines become (empty to delete them). Never copy the whole file. To add lines, use one nearby existing line "
        "as find and repeat it in replace. Also return a one-sentence explanation and verification (list of checks "
        "for the isolated CI runner). Preserve unrelated code. Do not modify infrastructure. For dependencies do not "
        "invent versions.",
        {"error": redact(log), "file_path": path, "before": before, "diagnosis": diagnosis},
        EditProposal.model_json_schema(),
        output_tokens=768,
    )
    proposal = EditProposal.model_validate(raw).model_dump()
    return {
        "after": apply_edits(before, proposal["edits"]),
        "explanation": proposal["explanation"],
        "verification": proposal["verification"],
    }


def suggest(log, path, before, diagnosis):
    editable_path(path)
    result = None
    if before.strip():
        try:
            result = suggest_edits(log, path, before, diagnosis)
        except ValueError:
            result = None  # Fall back to a complete reviewed file below.
    if result is None:
        raw = complete_json(
            "Propose a minimal reviewed fix to this one approved file. Return after (complete raw file text, no Markdown fences), explanation (string), verification (list of checks for the isolated CI runner). Preserve unrelated code. Do not modify infrastructure. For dependencies do not invent versions; describe required compatibility checks if evidence is insufficient.",
            {"error": redact(log), "file_path": path, "before": before, "diagnosis": diagnosis},
            Proposal.model_json_schema(),
        )
        result = Proposal.model_validate(raw).model_dump()
    if path.endswith(".py"):
        try:
            ast.parse(result["after"])
        except SyntaxError as exc:
            repaired = complete_json(
                "The proposed Python source has a syntax error. Return a corrected complete raw Python file in after, with explanation and verification. No Markdown fences. Preserve the requested minimal change.",
                {"before": before, "invalid_after": result["after"], "parse_error": str(exc)},
                Proposal.model_json_schema(),
            )
            result = Proposal.model_validate(repaired).model_dump()
            try:
                ast.parse(result["after"])
            except SyntaxError as final_exc:
                raise ValueError("Model patch remains syntactically invalid after one repair attempt") from final_exc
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
