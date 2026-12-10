"""Incident memory knowledge-base versioning (F6-5): every stored document records its knowledge-base version and
embedding model; retrieval never mixes in an incompatible version; legacy (unversioned) documents are read as
version 1 explicitly; reindex() rebuilds the collection from SQLite."""
import pytest

from tests.test_self_healing import AUTH


@pytest.fixture
def db(client):
    from backend.core.database import get_db
    from backend.main import app

    return next(app.dependency_overrides[get_db]())


def _incident(db, text, category="oom_killed"):
    from backend.services import incident_service

    row = incident_service.record(db, signal=text, diagnosis={"summary": text, "possible_causes": [text]})
    incident_service.enrich(db, row, category=category)
    return row


def _store_as(row, **meta_changes):
    """Overwrite the row's vector document with altered metadata (None removes a key), as an older or newer
    NEXORA would have written it."""
    from langchain_core.documents import Document

    from backend.services import incident_service

    meta = {**incident_service.metadata(row), **meta_changes}
    meta = {k: v for k, v in meta.items() if v is not None}
    incident_service.store().add_documents([Document(page_content=incident_service.document(row), metadata=meta)],
                                           ids=[f"incident-{row.id}"])


def test_indexed_documents_record_the_version_and_embedding_model(db):
    from backend.core.config import settings
    from backend.services import incident_service

    row = _incident(db, "container OOMKilled memory limit exceeded exit 137")
    stored = incident_service.store().get(include=["metadatas"])["metadatas"]
    assert stored == [incident_service.metadata(row)]
    assert stored[0]["kb_version"] == incident_service.KB_VERSION
    assert stored[0]["embedding_model"] == settings().embedding_model


def test_missing_version_is_the_legacy_version_and_unreadable_is_never_compatible():
    from backend.services import incident_service as memory

    assert memory.kb_version({}) == memory.LEGACY_KB_VERSION == 1
    assert memory.kb_version({"kb_version": 2}) == 2
    assert memory.kb_version({"kb_version": "garbage"}) is None
    model = "sentence-transformers/all-MiniLM-L6-v2"
    assert memory.compatible({"incident_id": 1}, model), "a legacy document stays usable"
    assert memory.compatible({"kb_version": memory.KB_VERSION, "embedding_model": model}, model)
    assert not memory.compatible({"kb_version": memory.KB_VERSION + 1, "embedding_model": model}, model)
    assert not memory.compatible({"kb_version": memory.KB_VERSION, "embedding_model": "other-model"}, model)
    assert not memory.compatible({"kb_version": "garbage"}, model)


def test_retrieval_keeps_legacy_documents_and_never_mixes_incompatible_versions(db):
    from backend.services import incident_service

    legacy = _incident(db, "container OOMKilled memory limit exceeded exit 137 in worker")
    current = _incident(db, "container OOMKilled memory limit exceeded exit 137 in api")
    newer = _incident(db, "container OOMKilled memory limit exceeded exit 137")
    other_model = _incident(db, "container OOMKilled memory limit exceeded exit 137 again")
    _store_as(legacy, kb_version=None, embedding_model=None)
    _store_as(newer, kb_version=incident_service.KB_VERSION + 1)
    _store_as(other_model, embedding_model="another-embedding-model")

    found = [i["incident_id"] for i in incident_service.similar(db, "container OOMKilled memory limit exceeded exit 137", k=5)]
    assert set(found) == {legacy.id, current.id}
    assert newer.id not in found and other_model.id not in found


def test_skipped_documents_do_not_shrink_the_answer(db):
    """The incompatible copies are the nearest documents; the search widens and still returns k compatible ones."""
    from backend.services import incident_service

    rows = [_incident(db, f"ImagePullBackOff manifest unknown registry tag v{n} for shop") for n in range(4)]
    for row in rows[:2]:
        _store_as(row, kb_version=incident_service.KB_VERSION + 1)
    hits = incident_service.search(incident_service.store(), "ImagePullBackOff manifest unknown registry tag", k=2,
                                   min_relevance=float("-inf"))
    assert sorted(meta["incident_id"] for meta, _ in hits) == [rows[2].id, rows[3].id]


def test_describe_reports_versions_and_whether_reindex_is_needed():
    from backend.services import incident_service as memory

    model = "m"
    report = memory.describe([{"incident_id": 1}, {"kb_version": 2, "embedding_model": "m"},
                              {"kb_version": 3, "embedding_model": "m"}, {"kb_version": 2, "embedding_model": "x"}], model)
    assert report["documents"] == 4
    assert report["kb_versions"] == {"1": 1, "2": 2, "3": 1}
    assert report["embedding_models"] == {"m": 2, "not recorded (legacy)": 1, "x": 1}
    assert report["legacy_documents"] == 1
    assert report["incompatible_documents"] == 2 and report["reindex_needed"] is True
    assert memory.describe([{"incident_id": 1}], model)["reindex_needed"] is False


def test_version_endpoint_and_reindex_rebuild_from_sqlite(client, db):
    from backend.services import incident_service

    legacy = _incident(db, "disk full no space left on device")
    stale = _incident(db, "probe failed readiness 503", "probe_failed")
    db.commit()
    _store_as(legacy, kb_version=None, embedding_model=None)
    _store_as(stale, kb_version=incident_service.KB_VERSION + 1)

    before = client.get("/api/incidents/memory/version", headers=AUTH).json()
    assert before["collection"] == incident_service.store_name()
    assert before["legacy_documents"] == 1 and before["incompatible_documents"] == 1 and before["reindex_needed"]
    assert stale.id not in [i["incident_id"] for i in incident_service.similar(db, "probe failed readiness 503", k=3)]

    after = client.post("/api/incidents/memory/reindex", headers=AUTH).json()
    assert after["reindexed"] == 2
    assert after["kb_versions"] == {str(incident_service.KB_VERSION): 2}
    assert after["legacy_documents"] == 0 and after["reindex_needed"] is False
    assert stale.id in [i["incident_id"] for i in incident_service.similar(db, "probe failed readiness 503", k=3)]
    assert client.get("/api/incidents/memory/version").status_code in {401, 403}


def test_version_endpoint_reports_an_unavailable_index(client, monkeypatch):
    from backend.services import incident_service

    def broken():
        raise RuntimeError("chroma down")

    monkeypatch.setattr(incident_service, "store", broken)
    assert client.get("/api/incidents/memory/version", headers=AUTH).status_code == 503
