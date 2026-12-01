"""Multi-tenant Phase 1: accounts, workspaces, memberships and hashed personal tokens.

Existing rows are kept. Every project, generation job and generation plan created before this revision belongs
to workspace 1, the owner's workspace (server_default 1). The owner account and workspace rows themselves are
created idempotently at startup by backend.services.accounts.ensure_owner.
"""
from alembic import op
import sqlalchemy as sa

revision = "0009_multi_tenant_access"
down_revision = "0008_release_environment"
branch_labels = None
depends_on = None

TENANT_TABLES = ("projects", "generation_jobs", "generation_plans")


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "users" not in tables:
        op.create_table(
            "users",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("username", sa.String(40), nullable=False, unique=True),
            sa.Column("platform_owner", sa.Boolean, nullable=False, server_default=sa.false()),
            sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.current_timestamp()),
            sa.Column("disabled_at", sa.DateTime, nullable=True),
            sqlite_autoincrement=True,
        )
    if "workspaces" not in tables:
        op.create_table(
            "workspaces",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("slug", sa.String(40), nullable=False, unique=True),
            sa.Column("name", sa.String(100), nullable=False),
            sa.Column("owner_user_id", sa.Integer, nullable=True),
            sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.current_timestamp()),
            sqlite_autoincrement=True,
        )
    if "workspace_members" not in tables:
        op.create_table(
            "workspace_members",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("workspace_id", sa.Integer, nullable=False, index=True),
            sa.Column("user_id", sa.Integer, nullable=False, index=True),
            sa.Column("role", sa.String(16), nullable=False),
            sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.current_timestamp()),
            sa.UniqueConstraint("workspace_id", "user_id", name="uq_workspace_member"),
        )
    if "access_tokens" not in tables:
        op.create_table(
            "access_tokens",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("user_id", sa.Integer, nullable=False, index=True),
            sa.Column("workspace_id", sa.Integer, nullable=False, index=True),
            sa.Column("name", sa.String(60), nullable=False),
            sa.Column("prefix", sa.String(16), nullable=False),
            sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
            sa.Column("scope", sa.String(16), nullable=False, server_default="full"),
            sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.current_timestamp()),
            sa.Column("expires_at", sa.DateTime, nullable=True),
            sa.Column("last_used_at", sa.DateTime, nullable=True),
            sa.Column("revoked_at", sa.DateTime, nullable=True),
            sqlite_autoincrement=True,
        )
    for table in TENANT_TABLES:
        if table in tables and "workspace_id" not in {c["name"] for c in inspector.get_columns(table)}:
            with op.batch_alter_table(table) as batch:
                batch.add_column(sa.Column("workspace_id", sa.Integer, nullable=False, server_default="1"))
            op.create_index(f"ix_{table}_workspace_id", table, ["workspace_id"])


def downgrade():
    for table in TENANT_TABLES:
        op.drop_index(f"ix_{table}_workspace_id", table)
        with op.batch_alter_table(table) as batch:
            batch.drop_column("workspace_id")
    for table in ("access_tokens", "workspace_members", "workspaces", "users"):
        op.drop_table(table)
