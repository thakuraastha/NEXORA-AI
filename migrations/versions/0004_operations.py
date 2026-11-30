"""Operational events (deduplicated watchdog findings and alerts, correlated into incidents) and heartbeats."""
from alembic import op
import sqlalchemy as sa

revision = "0004_operations"
down_revision = "0003_healing_runs"
branch_labels = None
depends_on = None


def upgrade():
    tables = sa.inspect(op.get_bind()).get_table_names()
    if "operational_events" not in tables:
        op.create_table(
            "operational_events",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("source", sa.String(32), nullable=False),
            sa.Column("kind", sa.String(96), nullable=False),
            sa.Column("key", sa.String(64), nullable=False),
            sa.Column("correlation_key", sa.String(200), nullable=False),
            sa.Column("severity", sa.String(16), nullable=False, server_default="warning"),
            sa.Column("status", sa.String(16), nullable=False, server_default="firing"),
            sa.Column("summary", sa.Text, nullable=False, server_default=""),
            sa.Column("labels_json", sa.JSON, nullable=False, server_default="{}"),
            sa.Column("evidence_json", sa.JSON, nullable=False, server_default="{}"),
            sa.Column("occurrences", sa.Integer, nullable=False, server_default="1"),
            sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
            sa.Column("recovery_level", sa.Integer, nullable=False, server_default="0"),
            sa.Column("recovery_log", sa.JSON, nullable=False, server_default="[]"),
            sa.Column("incident_id", sa.Integer, sa.ForeignKey("incidents.id", ondelete="SET NULL", name="fk_operational_events_incident_id_incidents")),
            sa.Column("healing_run_id", sa.Integer, sa.ForeignKey("healing_runs.id", ondelete="SET NULL", name="fk_operational_events_healing_run_id_healing_runs")),
            sa.Column("started_at", sa.DateTime, nullable=False, server_default=sa.func.current_timestamp()),
            sa.Column("first_seen", sa.DateTime, nullable=False, server_default=sa.func.current_timestamp()),
            sa.Column("last_seen", sa.DateTime, nullable=False, server_default=sa.func.current_timestamp()),
            sa.Column("next_attempt_at", sa.DateTime),
            sa.Column("resolved_at", sa.DateTime),
        )
        op.create_index("ix_operational_events_key", "operational_events", ["key"])
        op.create_index("ix_operational_events_correlation_key", "operational_events", ["correlation_key"])
        op.create_index("ix_operational_events_status", "operational_events", ["status"])
    if "heartbeats" not in tables:
        op.create_table(
            "heartbeats",
            sa.Column("name", sa.String(64), primary_key=True),
            sa.Column("status", sa.String(16), nullable=False, server_default="ok"),
            sa.Column("detail", sa.JSON, nullable=False, server_default="{}"),
            sa.Column("deadline_seconds", sa.Integer, nullable=False, server_default="600"),
            sa.Column("last_seen", sa.DateTime, nullable=False, server_default=sa.func.current_timestamp()),
        )


def downgrade():
    raise RuntimeError("Restore the pre-migration SQLite backup instead of dropping operational history")
