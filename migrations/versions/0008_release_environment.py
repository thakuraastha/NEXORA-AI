"""Release environments (spec 3.3/3.4): each deployment record names its environment (staging or
production) and the image digest its running pods resolved, so promotion can require a staging pass."""
from alembic import op
import sqlalchemy as sa

revision = "0008_release_environment"
down_revision = "0007_research_baseline"
branch_labels = None
depends_on = None

COLUMNS = [
    # Every release before this revision went to the single (production) application namespace.
    sa.Column("environment", sa.String(16), nullable=False, server_default="production"),
    sa.Column("image_digest", sa.String(71), nullable=False, server_default=""),
]


def upgrade():
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("deployments")}
    for column in COLUMNS:
        if column.name not in existing:
            op.add_column("deployments", column)


def downgrade():
    raise RuntimeError("Restore the pre-migration SQLite backup instead of dropping release history")
