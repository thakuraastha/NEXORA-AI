"""Incident severity reason (F1-5): the evidence that set an incident's severity, computed by
backend.services.severity for every source. Existing incidents keep their severity with an empty reason."""
from alembic import op
import sqlalchemy as sa

revision = "0010_incident_severity_reason"
down_revision = "0009_multi_tenant_access"
branch_labels = None
depends_on = None


def upgrade():
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("incidents")}
    if "severity_reason" not in existing:
        op.add_column("incidents", sa.Column("severity_reason", sa.Text, nullable=False, server_default=""))


def downgrade():
    raise RuntimeError("Restore the pre-migration SQLite backup instead of dropping incident history")
