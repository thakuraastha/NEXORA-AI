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
