from sqlalchemy import create_engine, event, DateTime
from sqlalchemy.types import TypeDecorator
from datetime import datetime, timezone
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
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()


SessionLocal = sessionmaker(engine, expire_on_commit=False)


class UTCDateTime(TypeDecorator):
    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return value.replace(tzinfo=timezone.utc) if value is not None and value.tzinfo is None else value

    def process_result_value(self, value, dialect):
        return value.replace(tzinfo=timezone.utc) if value is not None and value.tzinfo is None else value


class Base(DeclarativeBase):
    type_annotation_map = {datetime: UTCDateTime()}



def get_db():
    with SessionLocal() as session:
        yield session


def initialize():
    from backend.models import tables  # noqa: F401

    from backend.core.migrations import upgrade

    upgrade(engine)
