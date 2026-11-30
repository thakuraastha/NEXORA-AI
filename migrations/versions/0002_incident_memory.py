"""Incident memory: store failures, root causes, fixes and verified outcomes for retrieval."""
from alembic import op
import sqlalchemy as sa

revision = "0002_incident_memory"
down_revision = "0001_workspace_integrity"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    if "incidents" in sa.inspect(connection).get_table_names():
        return  # created by a fresh install's baseline create_all
    op.create_table(
        "incidents",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("project_id", sa.Integer, sa.ForeignKey("projects.id", ondelete="SET NULL", name="fk_incidents_project_id_projects")),
        sa.Column("diagnosis_id", sa.Integer, sa.ForeignKey("diagnoses.id", ondelete="SET NULL", name="fk_incidents_diagnosis_id_diagnoses")),
        sa.Column("source", sa.String, nullable=False, server_default="diagnosis"),
        sa.Column("signature", sa.String(64), nullable=False),
        sa.Column("signal", sa.Text, nullable=False),
        sa.Column("summary", sa.Text, nullable=False),
        sa.Column("root_cause", sa.Text, nullable=False, server_default=""),
        sa.Column("fix_json", sa.JSON, nullable=False, server_default="{}"),
        sa.Column("validation_status", sa.String, nullable=False, server_default="not_run"),
        sa.Column("deployment_status", sa.String, nullable=False, server_default="not_deployed"),
        sa.Column("resolution", sa.Text, nullable=False, server_default=""),
        sa.Column("occurrences", sa.Integer, nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.current_timestamp()),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.current_timestamp()),
    )
    op.create_index("ix_incidents_signature", "incidents", ["signature"])


def downgrade():
    raise RuntimeError("Restore the pre-migration SQLite backup instead of dropping incident history")
