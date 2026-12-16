"""Result files are evidence: the ablation runner, the retrieval evaluation and the chaos lab never silently replace
an earlier result."""
import json

import pytest

from scripts.result_files import ResultExists, refuse_existing, write_new
from tests.test_chaos_lab import lab  # noqa: F401 (fixture)


def test_write_new_refuses_an_existing_file(tmp_path):
    path = write_new(tmp_path / "r.json", {"a": 1})
    with pytest.raises(ResultExists):
        write_new(path, {"a": 2})
    assert json.loads(path.read_text()) == {"a": 1}
    with pytest.raises(SystemExit, match="refusing to overwrite"):
        refuse_existing(path)
    refuse_existing(path, force=True)  # an explicit --force is allowed through


def test_ablation_run_file_is_never_overwritten_and_latest_keeps_older_results(tmp_path):
    from scripts.run_ablations import save_report

    (tmp_path / "latest.json").write_text(json.dumps({"run_id": "legacy", "table": []}))  # no legacy.json exists
    save_report(tmp_path, "20261201T100000Z", {"run_id": "20261201T100000Z", "table": [1]})
    assert json.loads((tmp_path / "preserved-latest-legacy.json").read_text())["run_id"] == "legacy"
    assert json.loads((tmp_path / "latest.json").read_text())["table"] == [1]
    save_report(tmp_path, "20261201T110000Z", {"run_id": "20261201T110000Z", "table": [2]})
    assert json.loads((tmp_path / "20261201T100000Z.json").read_text())["table"] == [1]
    assert json.loads((tmp_path / "latest.json").read_text())["table"] == [2]
    with pytest.raises(ResultExists):
        save_report(tmp_path, "20261201T110000Z", {"run_id": "20261201T110000Z", "table": [3]})
    assert json.loads((tmp_path / "20261201T110000Z.json").read_text())["table"] == [2]
    assert json.loads((tmp_path / "latest.json").read_text())["table"] == [2], "a refused run does not move latest"


def test_retrieval_evaluation_refuses_an_existing_output_before_running(tmp_path, monkeypatch):
    from scripts import evaluate_incident_retrieval as evaluation

    ran = []
    report = {key: {} for key in ("source", "embedding_model", "queries", "documents", "results",
                                  "trusted_knowledge", "versioning")}
    monkeypatch.setattr(evaluation, "run", lambda args: ran.append(1) or report)
    monkeypatch.setattr(evaluation, "failed", lambda report: False)
    output = tmp_path / "eval.json"
    output.write_text("earlier result")
    with pytest.raises(SystemExit, match="refusing to overwrite"):
        evaluation.main(["--output", str(output)])
    assert ran == [] and output.read_text() == "earlier result"
    assert evaluation.main(["--output", str(output), "--force"]) == 0
    assert json.loads(output.read_text()) == report
    monkeypatch.setattr(evaluation, "ROOT", tmp_path)
    assert evaluation.main([]) == 0
    assert len(list((tmp_path / "data").glob("incident-retrieval-evaluation-*.json"))) == 1


def test_chaos_lab_refuses_an_existing_report_before_injecting(lab, tmp_path):  # noqa: F811
    report = tmp_path / "r.json"
    report.write_text("earlier experiment")
    with pytest.raises(SystemExit, match="refusing to overwrite"):
        lab.main(["--faults", "oom", "--confirm", "--report", str(report)])
    assert lab.state["patches"] == [] and report.read_text() == "earlier experiment"
