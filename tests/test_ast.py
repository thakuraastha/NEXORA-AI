from backend.services.ast_service import analyze


def test_ast_rules():
    report = analyze('import os\nclass Foo: pass\ndef run():\n    eval("1")', tools=False)
    assert report["counts"]["functions"] == 1
    assert report["counts"]["classes"] == 1
    assert report["counts"]["imports"] == 1
    assert {i["category"] for i in report["issues"]} == {"docstring", "risky-call"}
    assert not report["valid"]
    assert not analyze("def invalid(", tools=False)["valid"]


def test_long_function():
    report = analyze("def long():\n" + "    pass\n" * 55, tools=False)
    assert "length" in [i["category"] for i in report["issues"]]


def test_real_tools():
    report = analyze("import os\n")
    assert report["tools"]["ruff"]["status"] == "completed"
    assert report["tools"]["bandit"]["status"] == "completed"
    assert any(i["category"] == "ruff" for i in report["issues"])
