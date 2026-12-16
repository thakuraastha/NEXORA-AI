"""Measure incident-memory retrieval quality: recall@k, precision@k and MRR from real queries on a real Chroma index.

Incident memory is retrieval over stored incidents, not model training: this measures how well the vector index
returns past incidents of the right failure category, through the production path (incident_service.search, the
same document text, metadata, embedding model, knowledge-base version check and relevance threshold).

Sources (all read-only with respect to anything outside a temporary directory):
  default             build a temporary Chroma collection from the labelled fixtures in
                      tests/fixtures/incident_retrieval.json (a third of them stored in the legacy, unversioned
                      format, plus copies stamped with an incompatible version that must never be returned)
  --chroma-dir DIR    copy an existing Chroma persist directory to a temporary directory and query the copy;
                      the original is never opened. --collection names the collection (default: the configured
                      incident collection)
  --export FILE       a JSON export of a collection ({"ids", "documents", "metadatas"} as Chroma's get() returns,
                      or a list of {"document", "metadata"}), re-embedded with the configured model

A hit is relevant when its stored category equals the query's labelled category; the relevant set is every
compatible document of that category in the collection. Queries go through retrieval_query(redact(log)) exactly
as a new failure does. Exit status 1 when trusted-only retrieval returns an untrusted incident or any incompatible
knowledge-base version is returned.

    .venv/bin/python -m scripts.evaluate_incident_retrieval --output data/incident-retrieval-evaluation.json

The report goes to a new timestamped file by default (data/incident-retrieval-evaluation-<UTC time>.json); an
existing --output is never overwritten unless --force is given.
"""

import argparse
import json
import logging
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")  # a throw-away evaluation index never reports usage

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/incident_retrieval.json"
KS = (1, 3, 5)


def recall_at_k(ranked, relevant, k):
    """Share of the relevant documents found in the first k results; None when nothing is relevant."""
    if not relevant:
        return None
    return len(set(ranked[:k]) & set(relevant)) / len(relevant)


def precision_at_k(ranked, relevant, k):
    """Relevant results among the first k, divided by k (missing results count as not relevant)."""
    return len(set(ranked[:k]) & set(relevant)) / k


def reciprocal_rank(ranked, relevant):
    relevant = set(relevant)
    return next((1 / rank for rank, item in enumerate(ranked, 1) if item in relevant), 0.0)


def mean(values):
    values = [v for v in values if v is not None]
    return round(sum(values) / len(values), 4) if values else None


def metrics(results, ks=KS):
    """Aggregate per-query (ranked ids, relevant ids) pairs. Queries with no relevant document are listed, not
    averaged: they say nothing about ranking."""
    scored = [r for r in results if r["relevant"]]
    summary = {"evaluated_queries": len(scored), "queries_without_relevant_documents": len(results) - len(scored)}
    for k in ks:
        summary[f"recall@{k}"] = mean(recall_at_k(r["ranked"], r["relevant"], k) for r in scored)
        summary[f"precision@{k}"] = mean(precision_at_k(r["ranked"], r["relevant"], k) for r in scored)
    summary["mrr"] = mean(reciprocal_rank(r["ranked"], r["relevant"]) for r in scored)
    return summary


def fixture_rows(incidents):
    from backend.models.tables import Incident

    return [Incident(id=item["id"], source="self-healing", signal=item["signal"], summary=item["summary"],
                     root_cause=item["root_cause"], fix_json={"explanation": item["fix"]} if item["fix"] else {},
                     category=item["category"], severity=item["severity"], application=item["application"],
                     validation_status=item["validation_status"], deployment_status=item["deployment_status"])
            for item in incidents]


def temporary_store(directory, name="incident_retrieval_evaluation"):
    from langchain_chroma import Chroma

    from rag.embeddings import embeddings

    return Chroma(collection_name=name, embedding_function=embeddings(), persist_directory=str(directory),
                  collection_metadata={"hnsw:space": "cosine"})


def build_fixture_store(store, incidents):
    """Index the fixtures into an empty store as production does. Every third one is written in the legacy
    (pre-versioning) metadata format; one copy per category is written with an incompatible knowledge-base version
    or embedding model. Returns the incident ids of those incompatible copies."""
    from langchain_core.documents import Document

    from backend.services import incident_service as memory

    documents, ids, probes = [], [], []
    for row in fixture_rows(incidents):
        meta = memory.metadata(row)
        if row.id % 3 == 0:
            meta = {k: v for k, v in meta.items() if k not in {"kb_version", "embedding_model"}}
        documents.append(Document(page_content=memory.document(row), metadata=meta))
        ids.append(f"incident-{row.id}")
    seen = set()
    for row in fixture_rows(incidents):
        if row.category in seen:
            continue
        seen.add(row.category)
        probe = 100000 + row.id
        stale = ({"kb_version": memory.KB_VERSION + 1} if len(probes) % 2 == 0
                 else {"embedding_model": "an-incompatible-embedding-model"})
        documents.append(Document(page_content=memory.document(row), metadata={**memory.metadata(row), **stale,
                                                                               "incident_id": probe}))
        ids.append(f"incompatible-{probe}")
        probes.append(probe)
    store.add_documents(documents, ids=ids)
    return probes


def store_from_export(directory, path):
    from langchain_core.documents import Document

    data = json.loads(Path(path).read_text())
    if isinstance(data, dict):
        data = [{"document": d, "metadata": m} for d, m in zip(data["documents"], data["metadatas"])]
    store = temporary_store(directory)
    store.add_documents([Document(page_content=item["document"], metadata=item["metadata"] or {}) for item in data])
    return store


def copied_store(directory, chroma_dir, collection):
    """Query a copy: Chroma may write to its directory on open, so the original is never opened."""
    copy = Path(directory) / "chroma-copy"
    shutil.copytree(chroma_dir, copy)
    return temporary_store(copy, collection)


def evaluate(store, queries, ground_truth=None, probes=(), ks=KS):
    """Run every labelled query through incident_service.search on this store and score the results.

    ground_truth: {incident_id: trusted label} from the fixtures; without it (a live collection) the stored trusted
    metadata is the only label available, and the report says so."""
    from backend.core.security import redact
    from backend.services import incident_service as memory
    from backend.services.rag_service import retrieval_query

    stored = [m or {} for m in store.get(include=["metadatas"])["metadatas"]]
    model = memory.embedding_model()
    usable = [m for m in stored if memory.compatible(m, model)]
    if not stored:
        raise SystemExit("The collection is empty or does not exist; nothing to evaluate")
    if not usable:
        raise SystemExit("The collection holds no document of a compatible knowledge-base version; nothing to evaluate")
    label = ground_truth if ground_truth is not None else {m["incident_id"]: bool(m.get("trusted")) for m in usable}
    returned_ids, per_query = set(), []
    runs = {(setting, scope): [] for setting in ("served", "ranking") for scope in ("all", "trusted_only")}
    for number, query in enumerate(queries, 1):
        signal = retrieval_query(redact(query["log"]))
        entry = {"query": number, "category": query["category"], "excerpt": " ".join(query["log"].split())[:100]}
        for (setting, scope), results in runs.items():
            floor = memory.MIN_RELEVANCE if setting == "served" else float("-inf")
            where = {"trusted": True} if scope == "trusted_only" else None
            hits = memory.search(store, signal, k=max(ks), where=where, min_relevance=floor)
            ranked = [meta["incident_id"] for meta, _ in hits]
            returned_ids.update(ranked)
            relevant = [m["incident_id"] for m in usable if m.get("category") == query["category"]
                        and (scope == "all" or label.get(m["incident_id"]))]
            results.append({"ranked": ranked, "relevant": relevant})
            if setting == "served":
                entry[scope] = {"relevant_documents": len(relevant), "reciprocal_rank": reciprocal_rank(ranked, relevant),
                                "results": [{"incident_id": meta["incident_id"], "category": meta.get("category"),
                                             "relevance": round(score, 4), "trusted": label.get(meta["incident_id"]),
                                             "kb_version": memory.kb_version(meta)} for meta, score in hits]}
        per_query.append(entry)

    trusted_only_hits = [i for setting in ("served", "ranking") for r in runs[(setting, "trusted_only")] for i in r["ranked"]]
    served_hits = [i for r in runs[("served", "all")] for i in r["ranked"]]
    trusted_check = {
        "rule": "trusted only when validation_status == passed and deployment_status == deployed (incident_service.trusted)",
        "ground_truth": "hand labels in the fixtures" if ground_truth is not None else
                        "stored trusted metadata only (no independent labels for this collection)",
        "trusted_only_results": len(trusted_only_hits),
        "untrusted_in_trusted_only_results": sorted({i for i in trusted_only_hits if not label.get(i)}),
        "untrusted_in_unfiltered_served_results": sum(not label.get(i) for i in served_hits),
        "unfiltered_served_results": len(served_hits),
        "stored_label_mismatches": sorted(m["incident_id"] for m in usable
                                          if bool(m.get("trusted")) != bool(label.get(m["incident_id"]))),
    }
    incompatible_ids = {m["incident_id"] for m in stored if not memory.compatible(m, model)}
    legacy = {m["incident_id"] for m in stored if "kb_version" not in m}
    versions = {
        "collection": memory.describe(stored, model),
        "incompatible_documents": len(incompatible_ids),
        "incompatible_returned": sorted(returned_ids & incompatible_ids),
        "legacy_documents": len(legacy),
        "legacy_returned": sorted(returned_ids & legacy),
        "incompatible_probes": list(probes),
    }
    return {
        "embedding_model": model, "min_relevance": memory.MIN_RELEVANCE, "k": list(ks),
        "queries": len(queries), "documents": len(stored), "compatible_documents": len(usable),
        "categories": {c: sum(m.get("category") == c for m in usable) for c in sorted({m.get("category") for m in usable})},
        "results": {f"{setting}/{scope}": metrics(results, ks) for (setting, scope), results in runs.items()},
        "trusted_knowledge": trusted_check, "versioning": versions, "per_query": per_query,
    }


def evaluate_fixtures(store, fixtures):
    """Index the labelled fixtures into an empty store, evaluate, and check the trusted rule against the labels."""
    from backend.services.incident_service import trusted

    probes = build_fixture_store(store, fixtures["incidents"])
    labels = {item["id"]: item["trusted"] for item in fixtures["incidents"]}
    report = evaluate(store, fixtures["queries"], ground_truth=labels, probes=probes)
    report["trusted_knowledge"]["rule_disagrees_with_labels"] = [
        row.id for row in fixture_rows(fixtures["incidents"]) if trusted(row) != labels[row.id]]
    return report


def run(args):
    fixtures = json.loads(Path(args.fixtures).read_text())
    with tempfile.TemporaryDirectory(prefix="nexora-retrieval-eval-") as directory:
        if args.chroma_dir:
            from backend.services import incident_service as memory

            collection = args.collection or memory.store_name()
            store = copied_store(directory, args.chroma_dir, collection)
            report = evaluate(store, fixtures["queries"])
            source = {"mode": "chroma-copy", "chroma_dir": str(args.chroma_dir), "collection": collection}
        elif args.export:
            report = evaluate(store_from_export(directory, args.export), fixtures["queries"])
            source = {"mode": "export", "export": str(args.export)}
        else:
            report = evaluate_fixtures(temporary_store(directory), fixtures)
            source ={"mode": "fixtures", "fixtures": str(Path(args.fixtures).resolve().relative_to(ROOT))
                      if Path(args.fixtures).resolve().is_relative_to(ROOT) else str(args.fixtures)}
    return {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "source": source, **report,
            "notes": [
                "served: incident_service.search as similar() uses it (relevance >= min_relevance); "
                "ranking: the same search without the relevance threshold.",
                "trusted_only: the {'trusted': True} metadata filter; its relevant set is the trusted documents of the "
                "labelled category.",
                "precision@k divides by k even when fewer than k documents are relevant or returned.",
                "Retrieval over stored incidents; no model is trained or retrained.",
            ]}


def failed(report):
    trusted, versions = report["trusted_knowledge"], report["versioning"]
    return bool(trusted["untrusted_in_trusted_only_results"] or versions["incompatible_returned"]
                or trusted.get("rule_disagrees_with_labels"))


def main(argv=None):
    from datetime import datetime, timezone

    from scripts.result_files import refuse_existing, write_new

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fixtures", type=Path, default=FIXTURES, help="labelled incidents and queries (JSON)")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--chroma-dir", type=Path, help="existing Chroma persist directory (queried as a copy)")
    source.add_argument("--export", type=Path, help="JSON export of a collection")
    parser.add_argument("--collection", help="collection name with --chroma-dir")
    parser.add_argument("--output", type=Path, default=None,
                        help="default: data/incident-retrieval-evaluation-<UTC time>.json")
    parser.add_argument("--force", action="store_true", help="replace an existing --output file")
    args = parser.parse_args(argv)
    if args.output is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        args.output = ROOT / f"data/incident-retrieval-evaluation-{stamp}.json"
    refuse_existing(args.output, args.force)  # before the (slow) evaluation, not after it
    # search() warns on every skipped incompatible document; here they are counted in the report instead.
    logging.getLogger("nexora.incidents").setLevel(logging.ERROR)
    if args.chroma_dir and not args.chroma_dir.is_dir():
        parser.error(f"{args.chroma_dir} is not a directory")
    report = run(args)
    if args.force and args.output.exists():
        args.output.unlink()
    write_new(args.output, report)
    print(json.dumps({key: report[key] for key in ("source", "embedding_model", "queries", "documents", "results",
                                                   "trusted_knowledge", "versioning")}, indent=2))
    print(f"report: {args.output}", file=sys.stderr)
    return 1 if failed(report) else 0


if __name__ == "__main__":
    sys.exit(main())
