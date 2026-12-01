"""ChromaDB stores are opened once, one at a time.

Live 1 Dec: on every backend start the retrieval warm-up thread and the watchdog's first cycle opened Chroma at the
same moment; chromadb's shared client registry raised KeyError (AttributeError at 06:40) in one of them, and the
watchdog filed a critical "vector_store_unavailable" incident for a store that was healthy 2 minutes later.
"""
import sys
import threading
import time
import types

from backend.services.incident_service import store as real_incident_store  # conftest swaps in a fake per test


def test_concurrent_first_use_constructs_each_store_once_and_never_in_parallel(monkeypatch):
    from backend.services import incident_service
    import rag.retriever as retriever

    active, peak, built, guard = [0], [0], [], threading.Lock()

    class SlowChroma:
        def __init__(self, collection_name, **kwargs):
            with guard:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.05)  # the window in which a second construction used to start
            built.append(collection_name)
            with guard:
                active[0] -= 1

    # A stand-in module: CI installs no Chroma, and the real client must not be touched by a unit test.
    monkeypatch.setitem(sys.modules, "langchain_chroma", types.SimpleNamespace(Chroma=SlowChroma))
    monkeypatch.setattr(retriever, "embeddings", lambda: object())
    monkeypatch.setattr("rag.embeddings.embeddings", lambda: object())
    retriever.open_store.cache_clear()
    incident_service.open_store.cache_clear()
    try:
        results = []
        calls = [retriever.store] * 6 + [real_incident_store] * 6
        threads = [threading.Thread(target=lambda f=f: results.append(f())) for f in calls]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        assert len(results) == 12
        assert sorted(built) == ["nexora_runbooks", "nexora_runbooks_incidents"], "each store is constructed once"
        assert peak[0] == 1, "two Chroma clients were being constructed at the same time"
    finally:
        retriever.open_store.cache_clear()
        incident_service.open_store.cache_clear()
