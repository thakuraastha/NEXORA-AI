import pytest
from langchain_core.documents import Document
from backend.core.security import redact, editable_path
from backend.services.rag_service import diagnose
from backend.services.fix_service import suggest

PAYLOAD = {
    "summary": "Container restarted",
    "possible_causes": ["Application may have exited"],
    "evidence_line_numbers": [1],
    "recommended_checks": ["Inspect previous logs"],
    "corrective_actions": ["Review exit cause"],
    "uncertainty": "The exit code is not provided",
}


def test_redaction():
    output = redact("token=secret123 Authorization: Bearer abc123 password=hide sk-1234567890123456")
    for value in ["secret123", "abc123", "hide", "sk-1234567890123456"]:
        assert value not in output


def test_grounding(monkeypatch):
    monkeypatch.setattr(
        "backend.services.rag_service.retrieve",
        lambda q: [
            Document(page_content="Inspect exit code", metadata={"source": "kubernetes_errors.md#CrashLoopBackOff"})
        ],
    )
    monkeypatch.setattr("backend.services.rag_service.complete_json", lambda *a, **kw: PAYLOAD)
    result = diagnose("pod state CrashLoopBackOff")
    assert result["references"][0]["source"].endswith("CrashLoopBackOff")
    monkeypatch.setattr(
        "backend.services.rag_service.complete_json", lambda *a, **kw: {**PAYLOAD, "evidence_line_numbers": [99]}
    )
    from backend.services.rag_service import model_diagnosis

    # An ungrounded model answer (a nonexistent evidence line) is refused...
    with pytest.raises(ValueError):
        model_diagnosis("pod state CrashLoopBackOff")
    # ...and the operator gets an evidence-only deterministic diagnosis instead of the model's claim.
    fallback = diagnose("pod state CrashLoopBackOff")
    assert fallback["engine"] == "deterministic" and fallback["evidence"] == ["pod state CrashLoopBackOff"]
    assert fallback["confidence"] == "probable"


def test_fix_validation(monkeypatch):
    monkeypatch.setattr(
        "backend.services.fix_service.complete_json",
        lambda *a, **kw: {
            "after": "def valid():\n    return 1\n",
            "explanation": "Safe change",
            "verification": ["Run isolated CI"],
        },
    )
    result = suggest("error", "app/main.py", "pass\n", {})
    assert "+def valid()" in result["diff"]
    with pytest.raises(ValueError):
        editable_path(".github/workflows/ci.yml")
    with pytest.raises(ValueError):
        suggest("error", "../../escape", "", {})


@pytest.mark.integration
@pytest.mark.live
def test_real_retrieval():
    from rag.retriever import retrieve

    docs = retrieve("ImagePullBackOff unauthorized registry cannot pull image", k=3)
    assert any("ImagePullBackOff" in d.page_content for d in docs)


def test_invalid_python_patch_has_bounded_repair(monkeypatch):
    responses = iter(
        [
            # Edits that cannot be applied fall back to the full-file path.
            {"edits": [{"find": "not in the file", "replace": "x"}], "explanation": "Edit", "verification": ["Parse"]},
            {"after": "def broken(:", "explanation": "First draft", "verification": ["Parse source"]},
            {
                "after": "def fixed():\n    return 1\n",
                "explanation": "Corrected syntax",
                "verification": ["Run isolated CI"],
            },
        ]
    )
    monkeypatch.setattr("backend.services.fix_service.complete_json", lambda *args, **kw: next(responses))
    result = suggest("SyntaxError", "app/main.py", "def broken(:", {})
    assert "def fixed()" in result["after"]



def test_fix_edits_are_applied_exactly_and_fall_back_when_ambiguous(monkeypatch):
    from backend.services import fix_service

    before = "import os\n\ndef handler():\n    return os.getcwd()\n"
    monkeypatch.setattr(
        fix_service,
        "complete_json",
        lambda *a, **kw: {
            "edits": [{"find": "import os\n", "replace": "import os\nimport sys\n"}],
            "explanation": "Add the missing import",
            "verification": ["Run isolated CI"],
        },
    )
    result = fix_service.suggest("ModuleNotFoundError", "app/main.py", before, {})
    assert result["after"] == "import os\nimport sys\n\ndef handler():\n    return os.getcwd()\n"
    assert "+import sys" in result["diff"]
    with pytest.raises(ValueError, match="not unique"):
        fix_service.apply_edits("x = 1\nx = 1\n", [{"find": "x = 1", "replace": "x = 2"}])
