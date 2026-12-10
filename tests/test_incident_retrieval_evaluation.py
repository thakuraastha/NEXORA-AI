"""Retrieval quality evaluation (F6-5): metric arithmetic, and the evaluation run on the labelled fixtures through
the production search path. CI has no Chroma or embedding model, so the run uses the offline in-memory store from
conftest; the real-model numbers come from running scripts/evaluate_incident_retrieval.py locally."""
import json

import pytest

from scripts import evaluate_incident_retrieval as evaluation


def test_recall_precision_and_reciprocal_rank_by_hand():
    ranked, relevant = [7, 3, 9, 1, 4], [3, 4, 8]
    assert evaluation.recall_at_k(ranked, relevant, 1) == 0
    assert evaluation.recall_at_k(ranked, relevant, 3) == pytest.approx(1 / 3)
    assert evaluation.recall_at_k(ranked, relevant, 5) == pytest.approx(2 / 3)
    assert evaluation.precision_at_k(ranked, relevant, 1) == 0
    assert evaluation.precision_at_k(ranked, relevant, 3) == pytest.approx(1 / 3)
    assert evaluation.precision_at_k(ranked, relevant, 5) == pytest.approx(2 / 5)
    assert evaluation.reciprocal_rank(ranked, relevant) == 0.5
    assert evaluation.reciprocal_rank([1, 2], relevant) == 0.0
    assert evaluation.recall_at_k(ranked, [], 3) is None, "nothing relevant: recall is undefined, not zero"
    assert evaluation.precision_at_k([3], relevant, 3) == pytest.approx(1 / 3), "missing results are not relevant"


def test_metrics_average_only_queries_with_relevant_documents():
    report = evaluation.metrics([{"ranked": [1, 2], "relevant": [1]}, {"ranked": [5, 2], "relevant": [2, 9]},
                                 {"ranked": [4], "relevant": []}], ks=(1, 2))
    assert report["evaluated_queries"] == 2 and report["queries_without_relevant_documents"] == 1
    assert report["recall@1"] == 0.5          # (1 + 0) / 2
    assert report["recall@2"] == 0.75         # (1 + 1/2) / 2
    assert report["precision@1"] == 0.5       # (1 + 0) / 2
    assert report["precision@2"] == 0.5       # (1/2 + 1/2) / 2
    assert report["mrr"] == 0.75              # (1 + 1/2) / 2
    assert evaluation.metrics([])["mrr"] is None


def _fixtures():
    return json.loads(evaluation.FIXTURES.read_text())


def test_fixtures_are_labelled_consistently():
    from backend.services.rag_service import SIGNATURES

    data = _fixtures()
    known = {name for name, *_ in SIGNATURES}
    assert {i["category"] for i in data["incidents"]} <= known
    queried = {q["category"] for q in data["queries"]}
    assert queried == {"crash_loop", "image_pull", "oom_killed", "functional_error", "invalid_env", "cpu_throttled"}
    for category in queried:
        assert sum(i["category"] == category for i in data["incidents"]) >= 3
        assert any(i["category"] == category and i["trusted"] for i in data["incidents"])
        assert any(i["category"] == category and not i["trusted"] for i in data["incidents"])


def test_fixture_evaluation_runs_the_production_path_and_holds_the_trust_and_version_rules(incident_memory):
    report = evaluation.evaluate_fixtures(incident_memory(), _fixtures())

    assert report["queries"] == 12
    for name, result in report["results"].items():
        assert result["evaluated_queries"] == 12, name
        for key, value in result.items():
            if key.startswith(("recall@", "precision@", "mrr")):
                assert 0 <= value <= 1, (name, key)
    trust = report["trusted_knowledge"]
    assert trust["trusted_only_results"] > 0
    assert trust["untrusted_in_trusted_only_results"] == []
    assert trust["stored_label_mismatches"] == [] and trust["rule_disagrees_with_labels"] == []
    versions = report["versioning"]
    assert versions["incompatible_documents"] == len(versions["incompatible_probes"]) == 8
    assert versions["incompatible_returned"] == []
    assert versions["legacy_documents"] == 6 and versions["collection"]["reindex_needed"] is True
    assert report["compatible_documents"] == 20
    assert not evaluation.failed(report)


def test_an_untrusted_incident_in_trusted_results_fails_the_evaluation(incident_memory):
    """The check is independent of the stored flag: an incident labelled untrusted but stored as trusted is caught."""
    data = _fixtures()
    store = incident_memory()
    evaluation.build_fixture_store(store, data["incidents"])
    labels = {i["id"]: i["trusted"] for i in data["incidents"]}
    labels[7] = False  # stored as trusted (validation passed, deployed); the label now says it is not
    report = evaluation.evaluate(store, data["queries"], ground_truth=labels)
    assert 7 in report["trusted_knowledge"]["untrusted_in_trusted_only_results"]
    assert 7 in report["trusted_knowledge"]["stored_label_mismatches"]
    assert evaluation.failed(report)
