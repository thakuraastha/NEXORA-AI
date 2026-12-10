"""Guarded, versioned schema upgrades, run before serving requests or workers."""
from pathlib import Path
import os
import sqlite3
from datetime import datetime, timezone
from alembic import command
from alembic.config import Config
from backend.core.config import ROOT

# Latest Alembic revision; a database already at head skips the guarded upgrade path.
HEAD = "0011_platform_release_history"


def upgrade(engine):
    from sqlalchemy import inspect, text

    if "alembic_version" in inspect(engine).get_table_names():
        with engine.connect() as connection:
            if connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD:
                return
    if engine.dialect.name == "sqlite" and engine.url.database not in {None, "", ":memory:"}:
        path = Path(engine.url.database)
        # A file backup preserves legacy/orphan records before reconciliation.
        if path.exists() and path.stat().st_size:
            backup = path.parent / "backups" / ("schema-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + ".sqlite")
            backup.parent.mkdir(exist_ok=True)
            fd = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            with sqlite3.connect(path) as source, sqlite3.connect(backup) as target:
                source.backup(target)
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    with engine.connect() as connection:
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "head")
