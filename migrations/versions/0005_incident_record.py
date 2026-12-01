"""Structured incident record (spec 11): application, severity, category, confidence, commit, image digest,
deployment version, metrics, events, recovery duration and lessons learned."""
from alembic import op
import sqlalchemy as sa

revision = "0005_incident_record"
down_revision = "0004_operations"
branch_labels = None
depends_on = None

COLUMNS = [
    sa.Column("application", sa.String(200), nullable=False, server_default=""),
    sa.Column("severity", sa.String(16), nullable=False, server_default="unknown"),
    sa.Column("category", sa.String(64), nullable=False, server_default="unknown"),
    sa.Column("confidence", sa.String(32), nullable=False, server_default=""),
    sa.Column("commit_sha", sa.String(40)),
    sa.Column("image_digest", sa.String(300)),
    sa.Column("deployment_version", sa.String(64)),
    sa.Column("metrics_json", sa.JSON, nullable=False, server_default="{}"),
    sa.Column("events_json", sa.JSON, nullable=False, server_default="[]"),
    sa.Column("recovery_seconds", sa.Float),
    sa.Column("lessons_learned", sa.Text, nullable=False, server_default=""),
]


def upgrade():
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("incidents")}
    for column in COLUMNS:
        if column.name not in existing:
            op.add_column("incidents", column)
    if "ix_incidents_category" not in {i["name"] for i in sa.inspect(op.get_bind()).get_indexes("incidents")}:
        op.create_index("ix_incidents_category", "incidents", ["category"])


def downgrade():
    raise RuntimeError("Restore the pre-migration SQLite backup instead of dropping incident history")
