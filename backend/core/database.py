from sqlalchemy import create_engine, event, DateTime
from sqlalchemy.types import TypeDecorator
from datetime import datetime, timezone
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker, with_loader_criteria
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


@event.listens_for(Session, "do_orm_execute")
def tenant_filter(state):
    """Limit every ORM read of a tenant model to the request's workspace (Session.get included).

    The scope is set per request by the telemetry middleware; background workers leave it unset."""
    from backend.core.tenancy import scope

    workspace = scope.get()
    if workspace is None or not state.is_select or state.execution_options.get("all_workspaces"):
        return
    from backend.models.tables import TENANT_MODELS

    state.statement = state.statement.options(
        *[with_loader_criteria(model, model.workspace_id == workspace, include_aliases=True) for model in TENANT_MODELS]
    )


@event.listens_for(Session, "before_flush")
def stamp_workspace(session, context, instances):
    """New tenant rows belong to the request's workspace (the owner workspace outside requests)."""
    from backend.core.tenancy import OWNER_WORKSPACE, scope
    from backend.models.tables import TENANT_MODELS

    workspace = scope.get()
    for item in session.new:
        if isinstance(item, TENANT_MODELS) and item.workspace_id is None:
            if workspace is not None and workspace < 0:
                raise PermissionError("Anonymous callers cannot create workspace data")
            item.workspace_id = workspace if workspace is not None else OWNER_WORKSPACE



def get_db():
    with SessionLocal() as session:
        yield session


def initialize():
    from backend.models import tables  # noqa: F401

    from backend.core.migrations import upgrade

    upgrade(engine)
    from backend.services.accounts import ensure_owner

    with SessionLocal() as session:
        ensure_owner(session)
