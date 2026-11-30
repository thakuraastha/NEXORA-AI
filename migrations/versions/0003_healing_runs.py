"""Self-healing runs: detection, diagnosis, remediation plan, isolated validation, approval, outcome."""
from alembic import op
import sqlalchemy as sa

revision = "0003_healing_runs"
down_revision = "0002_incident_memory"
branch_labels = None
depends_on = None


def upgrade():
    if "healing_runs" in sa.inspect(op.get_bind()).get_table_names():
        return  # created by a fresh install's baseline create_all
    op.create_table(
        "healing_runs",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("incident_id", sa.Integer, sa.ForeignKey("incidents.id", ondelete="SET NULL", name="fk_healing_runs_incident_id_incidents")),
        sa.Column("trigger", sa.String, nullable=False, server_default="alert"),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("namespace", sa.String, nullable=False),
        sa.Column("deployment", sa.String, nullable=False),
        sa.Column("alert", sa.String, nullable=False, server_default=""),
        sa.Column("status", sa.String, nullable=False, server_default="detected"),
        sa.Column("message", sa.Text, nullable=False, server_default=""),
        sa.Column("evidence_json", sa.JSON, nullable=False, server_default="{}"),
        sa.Column("plan_json", sa.JSON, nullable=False, server_default="{}"),
        sa.Column("validation_json", sa.JSON, nullable=False, server_default="{}"),
        sa.Column("content_hash", sa.String(64), nullable=False, server_default=""),
        sa.Column("approved_by", sa.String, nullable=False, server_default=""),
        sa.Column("detected_at", sa.DateTime, nullable=False, server_default=sa.func.current_timestamp()),
        sa.Column("diagnosed_at", sa.DateTime),
        sa.Column("validated_at", sa.DateTime),
        sa.Column("resolved_at", sa.DateTime),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.current_timestamp()),
    )
    op.create_index("ix_healing_runs_fingerprint", "healing_runs", ["fingerprint"])
    op.create_index("ix_healing_runs_status", "healing_runs", ["status"])


def downgrade():
    raise RuntimeError("Restore the pre-migration SQLite backup instead of dropping healing history")
