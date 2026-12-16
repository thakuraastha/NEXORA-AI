import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from backend.main import app
from backend.core.database import Base, get_db
from backend.core.config import settings


@pytest.fixture
def client(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)

    def db():
        with factory() as session:
            yield session

    # StaticPool shares one SQLite connection. Complete scan work before fixture
    # teardown so a worker cannot execute while that connection is being closed.
    from backend.services.deadcode.scans import run_scan

    monkeypatch.setattr("backend.api.deadcode.schedule", lambda identifier, session: run_scan(identifier, factory))
    # The validation worker thread is not started under TestClient: API tests run the queued run inline.
    from backend.models.tables import ValidationRun
    from backend.services import validation_runs

    def inline_validation(session, run):
        validation_runs.run_one(factory)
        session.expire_all()
        return session.get(ValidationRun, run.id)

    monkeypatch.setattr("backend.api.workflow.await_run", inline_validation)
    app.dependency_overrides[get_db] = db
    settings().admin_token = "test-secret"
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()
    engine.dispose()


@pytest.fixture(autouse=True)
def unit_network_boundary(monkeypatch, request):
    if request.node.get_closest_marker("integration"):
        return
    import httpx

    def blocked(*args, **kwargs):
        raise AssertionError("Unit test attempted an unmocked external network request")

    async def blocked_async(*args, **kwargs):
        raise AssertionError("Unit test attempted an unmocked external network request")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked_async)


class TokenEmbeddings:
    """Deterministic, offline embeddings for tests: hashed bag of words, L2-normalised.

    Texts that share words are close in cosine space, so incident recall can be exercised without
    downloading the production sentence-transformers model.
    """

    size = 256

    def _vector(self, text):
        import hashlib
        import math
        import re

        vector = [0.0] * self.size
        for token in re.findall(r"[a-z_]{3,}", text.lower()):
            vector[int(hashlib.md5(token.encode()).hexdigest(), 16) % self.size] += 1.0
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector]

    def embed_documents(self, texts):
        return [self._vector(t) for t in texts]

    def embed_query(self, text):
        return self._vector(text)


@pytest.fixture(autouse=True)
def incident_memory(monkeypatch, request):
    """Each unit test gets its own in-memory incident index with offline embeddings."""
    if request.node.get_closest_marker("integration"):
        return None
    from functools import lru_cache

    from backend.services import incident_service

    @lru_cache
    def store():
        # langchain-core's in-memory store (cosine relevance): no Chroma or model download in CI.
        from langchain_core.vectorstores import InMemoryVectorStore

        class CosineStore(InMemoryVectorStore):
            def _select_relevance_score_fn(self):
                return lambda similarity: similarity  # scores are already cosine similarities

            def similarity_search_with_relevance_scores(self, query, k=4, filter=None, **kwargs):
                # Chroma's dict filter ({"field": value} or {"$and": [...]}) on metadata, as in production.
                if isinstance(filter, dict):
                    clauses = filter.get("$and", [filter])
                    wanted = {k: v for clause in clauses for k, v in clause.items()}
                    filter = lambda doc: all(doc.metadata.get(k) == v for k, v in wanted.items())  # noqa: E731
                return super().similarity_search_with_relevance_scores(query, k=k, filter=filter, **kwargs)

            def get(self, include=None, **kwargs):
                # Chroma's collection read (ids and metadatas), used to report knowledge-base versions.
                return {"ids": list(self.store), "metadatas": [item["metadata"] for item in self.store.values()]}

        return CosineStore(TokenEmbeddings())

    monkeypatch.setattr(incident_service, "store", store)
    return store


@pytest.fixture(autouse=True)
def fresh_ci_snapshots():
    """CI views cache GitHub reads for 60 s per process; every test starts without them."""
    from backend.services.ci_runs import SNAPSHOTS

    SNAPSHOTS.clear()
    yield
    SNAPSHOTS.clear()
