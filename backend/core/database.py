from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from backend.core.config import ROOT, settings

(ROOT / "data").mkdir(exist_ok=True)
engine = create_engine(
    settings().database_url,
    connect_args={"check_same_thread": False} if settings().database_url.startswith("sqlite") else {},
)
if engine.dialect.name == "sqlite":

    @event.listens_for(engine, "connect")
    def sqlite_settings(connection, record):
        cursor = connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()


SessionLocal = sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    with SessionLocal() as session:
        yield session


def initialize():
    from backend.models import tables  # noqa: F401

    Base.metadata.create_all(engine)
    from scripts.migrate_dead_code import upgrade

    upgrade(engine)
