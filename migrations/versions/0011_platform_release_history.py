"""Platform release history (DEP-11, CD-9): a platform deploy is recorded as a deployment with environment
"platform", its tested commit SHA and when it started (deployed_at is when it finished). A rollback of a platform
deploy is recorded as a rollback event linked to that row, naming the restored revisions."""
from alembic import op
import sqlalchemy as sa

revision = "0011_platform_release_history"
down_revision = "0010_incident_severity_reason"
branch_labels = None
depends_on = None

COLUMNS = [
    # Application releases before this revision have no commit SHA or start time recorded.
    sa.Column("commit_sha", sa.String(40), nullable=False, server_default=""),
    sa.Column("started_at", sa.DateTime, nullable=True),
]


def upgrade():
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("deployments")}
    for column in COLUMNS:
        if column.name not in existing:
            op.add_column("deployments", column)


def downgrade():
    raise RuntimeError("Restore the pre-migration SQLite backup instead of dropping release history")
