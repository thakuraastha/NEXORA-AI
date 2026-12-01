"""Operator-set runtime settings that survive a restart: the active research baseline (B/C/D/E)."""
from alembic import op
import sqlalchemy as sa

revision = "0007_research_baseline"
down_revision = "0006_vulnerability_scans"
branch_labels = None
depends_on = None


def upgrade():
    if "platform_settings" in sa.inspect(op.get_bind()).get_table_names():
        return  # created by a fresh install's baseline create_all
    op.create_table(
        "platform_settings",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("value", sa.String(200), nullable=False),
        sa.Column("updated_by", sa.String(64), nullable=False, server_default=""),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.current_timestamp()),
    )


def downgrade():
    op.drop_table("platform_settings")
