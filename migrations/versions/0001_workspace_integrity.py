"""Baseline legacy workspaces and enforce project lineage integrity."""
from alembic import op
import sqlalchemy as sa
from backend.core.database import Base
from backend.models import tables  # noqa: F401

revision = "0001_workspace_integrity"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    Base.metadata.create_all(connection)
    # Legacy create_all deployments may predate additive columns. Use documented
    # defaults and refuse an unknown required column rather than inventing data.
    for table in Base.metadata.sorted_tables:
        present = {c["name"] for c in sa.inspect(connection).get_columns(table.name)}
        for column in table.columns:
            if column.name in present:
                continue
            copy = sa.Column(column.name, column.type, nullable=True)
            op.add_column(table.name, copy)
            if column.default is not None and not column.default.is_callable:
                connection.execute(table.update().values({column.name: column.default.arg}))
            elif column.name.endswith("_at") or column.name in {"first_seen", "last_seen"}:
                connection.execute(table.update().values({column.name: sa.func.current_timestamp()}))
            elif not column.nullable:
                raise RuntimeError(f"Explicit backfill required for {table.name}.{column.name}")
    if connection.dialect.name != "sqlite":
        return
    # Null old operational references; remove orphan-only source authorization.
    for name in ["code_reviews", "pipeline_runs", "deployments", "diagnoses"]:
        connection.exec_driver_sql(f'UPDATE "{name}" SET project_id=NULL WHERE project_id NOT IN (SELECT id FROM projects)')
    for name in ["artifact_checks", "project_github_bindings"]:
        connection.exec_driver_sql(f'DELETE FROM "{name}" WHERE project_id NOT IN (SELECT id FROM projects)')
    with op.batch_alter_table("projects", recreate="always", table_kwargs={"sqlite_autoincrement": True}):
        pass
    naming = {"fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s"}
    for table, action in [("code_reviews", "SET NULL"), ("pipeline_runs", "SET NULL"), ("deployments", "SET NULL"), ("diagnoses", "SET NULL"), ("artifact_checks", "CASCADE"), ("project_github_bindings", "CASCADE")]:
        foreign_keys = sa.inspect(connection).get_foreign_keys(table)
        with op.batch_alter_table(table, recreate="always", naming_convention=naming) as batch:
            for fk in foreign_keys:
                if fk["constrained_columns"] == ["project_id"]:
                    batch.drop_constraint(fk["name"] or f"fk_{table}_project_id_projects", type_="foreignkey")
            batch.create_foreign_key(f"fk_{table}_project_id_projects", "projects", ["project_id"], ["id"], ondelete=action)
    # Preserve duplicate records in the schema backup, then retain their latest row.
    connection.exec_driver_sql("DELETE FROM pipeline_runs WHERE github_run_id != '' AND id NOT IN (SELECT MAX(id) FROM pipeline_runs WHERE github_run_id != '' GROUP BY github_run_id)")
    if "uq_pipeline_github_run" not in {i["name"] for i in sa.inspect(connection).get_indexes("pipeline_runs")} :
        op.create_index("uq_pipeline_github_run", "pipeline_runs", ["github_run_id"], unique=True, sqlite_where=sa.text("github_run_id != ''"))
    if "ix_trace_spans_created_at" not in {i["name"] for i in sa.inspect(connection).get_indexes("trace_spans")}:
        op.create_index("ix_trace_spans_created_at", "trace_spans", ["created_at"])


def downgrade():
    raise RuntimeError("Restore the pre-migration SQLite backup instead of discarding lineage constraints")
