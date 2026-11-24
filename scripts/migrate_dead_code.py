"""Idempotent additive migration; existing NEXORA records are preserved."""

from sqlalchemy import text
from backend.models.tables import DeadScan, DeadFinding, DeadOccurrence, DeadReviewEvent, DeadPatch


def upgrade(engine):
    with engine.begin() as connection:
        for model in [DeadScan, DeadFinding, DeadOccurrence, DeadReviewEvent, DeadPatch]:
            model.__table__.create(connection, checkfirst=True)
        connection.execute(text("CREATE TABLE IF NOT EXISTS feature_migrations (version VARCHAR(100) PRIMARY KEY)"))
        exists = connection.execute(
            text("SELECT version FROM feature_migrations WHERE version=:version"), {"version": "dead_code_v1"}
        ).first()
        if not exists:
            connection.execute(
                text("INSERT INTO feature_migrations (version) VALUES (:version)"), {"version": "dead_code_v1"}
            )


if __name__ == "__main__":
    from backend.core.database import engine

    upgrade(engine)
    print("dead_code_v1: additive migration complete")
