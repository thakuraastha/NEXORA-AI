from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from backend.core.config import ROOT, settings

(ROOT / "data").mkdir(exist_ok=True)
engine = create_engine(settings().database_url, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    with SessionLocal() as session:
        yield session


def initialize():
    from backend.models import tables  # noqa: F401

    Base.metadata.create_all(engine)
