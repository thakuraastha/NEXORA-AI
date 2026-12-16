"""Artifact-bound approvals: an append-only approval_records table.

Each row records who (resolved identity and role) approved which exact artifact: a project's source hash, the
commit and image digest a release resolved, a delivery, or a self-healing plan hash. Release decisions read these
rows instead of the single mutable projects.approved_hash column, which stays for compatibility. Existing
approved_hash values are not copied in: they carry no approver identity, so the first release after this
migration needs a new operator approval.
"""
from alembic import op
import sqlalchemy as sa

revision = "0012_approval_records"
down_revision = "0011_platform_release_history"
branch_labels = None
depends_on = None

TRIGGERS = [
    "CREATE TRIGGER IF NOT EXISTS approval_records_no_update BEFORE UPDATE ON approval_records "
    "BEGIN SELECT RAISE(ABORT, 'approval records are append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS approval_records_no_delete BEFORE DELETE ON approval_records "
    "BEGIN SELECT RAISE(ABORT, 'approval records are append-only'); END",
]


def upgrade():
    bind = op.get_bind()
    if "approval_records" not in sa.inspect(bind).get_table_names():  # a fresh install's baseline create_all made it
        op.create_table(
            "approval_records",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("subject_type", sa.String(32), nullable=False),
            sa.Column("subject_id", sa.String(120), nullable=False),
            sa.Column("workspace_id", sa.Integer, nullable=True),
            sa.Column("content_hash", sa.String(64), nullable=False, server_default=""),
            sa.Column("source_revision", sa.String(40), nullable=False, server_default=""),
            sa.Column("image_digest", sa.String(71), nullable=True),
            sa.Column("approver", sa.String(100), nullable=False),
            sa.Column("approver_role", sa.String(16), nullable=False),
            sa.Column("parent_id", sa.Integer, sa.ForeignKey("approval_records.id"), nullable=True),
            sa.Column("use_key", sa.String(120), nullable=True),
            sa.Column("reason", sa.Text, nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.func.current_timestamp()),
            sa.UniqueConstraint("use_key", name="uq_approval_records_use_key"),
            sqlite_autoincrement=True,
        )
        op.create_index("ix_approval_records_subject", "approval_records", ["subject_type", "subject_id"])
        op.create_index("ix_approval_records_parent_id", "approval_records", ["parent_id"])
    if bind.dialect.name == "sqlite":
        for statement in TRIGGERS:
            bind.exec_driver_sql(statement)


def downgrade():
    bind = op.get_bind()
    if "approval_records" not in sa.inspect(bind).get_table_names():
        return
    # Approval history is audit evidence: never drop recorded approvals; restore the pre-migration backup instead.
    if bind.exec_driver_sql("SELECT COUNT(*) FROM approval_records").scalar():
        raise RuntimeError("approval_records holds approvals; restore the pre-migration SQLite backup instead of dropping them")
    op.drop_table("approval_records")
