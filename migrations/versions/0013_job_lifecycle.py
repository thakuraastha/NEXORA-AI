"""Durable job lifecycle: transition history, idempotency keys, durable validation runs, unique platform releases.

- state_transitions: append-only history of every lifecycle change (entity, from, to, actor, reason), immutable
  like approval_records (ORM refusal plus SQLite triggers).
- generation_jobs: idempotency_key + request_hash (unique per workspace and key) and project_id (the project the
  job saved; backfilled from result_json). Jobs left "interrupted" by an older backend become "recoverable", with
  a transition row naming this migration.
- validation_runs: one durable runtime validation per request (queued/running/passed/failed/unavailable/recoverable).
- release_requests: one row per direct release, with an optional idempotency key unique per workspace.
- deployments: a unique index on (environment, commit_sha, started_at) for platform releases. Existing duplicate
  platform rows are not deleted: the upgrade stops and names them, so an operator decides which one is evidence.
"""
from alembic import op
import sqlalchemy as sa

revision = "0013_job_lifecycle"
down_revision = "0012_approval_records"
branch_labels = None
depends_on = None

TRIGGERS = [
    "CREATE TRIGGER IF NOT EXISTS state_transitions_no_update BEFORE UPDATE ON state_transitions "
    "BEGIN SELECT RAISE(ABORT, 'state transitions are append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS state_transitions_no_delete BEFORE DELETE ON state_transitions "
    "BEGIN SELECT RAISE(ABORT, 'state transitions are append-only'); END",
]
PLATFORM = sa.text("environment = 'platform'")
ACTIVE = sa.text("status IN ('queued', 'running')")


def _tables(bind):
    return set(sa.inspect(bind).get_table_names())


def _indexes(bind, table):
    inspector = sa.inspect(bind)
    return {i["name"] for i in inspector.get_indexes(table)} | {
        c["name"] for c in inspector.get_unique_constraints(table) if c.get("name")}


def upgrade():
    bind = op.get_bind()
    tables = _tables(bind)
    # A fresh install's baseline create_all (0001) already made the tables, columns and indexes below.
    if "state_transitions" not in tables:
        op.create_table(
            "state_transitions",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("entity_type", sa.String(32), nullable=False),
            sa.Column("entity_id", sa.String(64), nullable=False),
            sa.Column("from_state", sa.String(32), nullable=False, server_default=""),
            sa.Column("to_state", sa.String(32), nullable=False),
            sa.Column("actor", sa.String(100), nullable=False),
            sa.Column("reason", sa.Text, nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.func.current_timestamp()),
            sqlite_autoincrement=True,
        )
        op.create_index("ix_state_transitions_entity", "state_transitions", ["entity_type", "entity_id"])
    if bind.dialect.name == "sqlite":
        for statement in TRIGGERS:
            bind.exec_driver_sql(statement)
    if "validation_runs" not in tables:
        op.create_table(
            "validation_runs",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("project_id", sa.Integer, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
            sa.Column("workspace_id", sa.Integer, nullable=False, server_default="1"),
            sa.Column("content_hash", sa.String(64), nullable=False),
            sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
            sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
            sa.Column("result", sa.JSON, nullable=False),
            sa.Column("message", sa.Text, nullable=False, server_default=""),
            sa.Column("requested_by", sa.String(100), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_validation_runs_project_id", "validation_runs", ["project_id"])
        op.create_index("ix_validation_runs_workspace_id", "validation_runs", ["workspace_id"])
        op.create_index("ix_validation_runs_status", "validation_runs", ["status"])
        op.create_index("uq_validation_runs_active", "validation_runs", ["project_id", "content_hash"], unique=True,
                        sqlite_where=ACTIVE, postgresql_where=ACTIVE)
    if "release_requests" not in tables:
        op.create_table(
            "release_requests",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("workspace_id", sa.Integer, nullable=False, server_default="1"),
            sa.Column("idempotency_key", sa.String(200), nullable=True),
            sa.Column("request_hash", sa.String(64), nullable=False),
            sa.Column("deployment_name", sa.String(63), nullable=False),
            sa.Column("environment", sa.String(16), nullable=False),
            sa.Column("project_id", sa.Integer, sa.ForeignKey("projects.id", ondelete="SET NULL"), nullable=True),
            sa.Column("generation_job_id", sa.String(64), nullable=True),
            sa.Column("image", sa.String(300), nullable=False),
            sa.Column("status", sa.String(16), nullable=False, server_default="releasing"),
            sa.Column("response_status", sa.Integer, nullable=True),
            sa.Column("response_json", sa.JSON, nullable=True),
            sa.Column("actor", sa.String(100), nullable=False, server_default=""),
            sa.Column("message", sa.Text, nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("workspace_id", "idempotency_key", name="uq_release_requests_idempotency"),
            sqlite_autoincrement=True,
        )
        op.create_index("ix_release_requests_workspace_id", "release_requests", ["workspace_id"])
        op.create_index("ix_release_requests_status", "release_requests", ["status"])

    columns = {c["name"] for c in sa.inspect(bind).get_columns("generation_jobs")}
    for column in [sa.Column("idempotency_key", sa.String(200), nullable=True),
                   sa.Column("request_hash", sa.String(64), nullable=True),
                   sa.Column("project_id", sa.Integer, nullable=True)]:
        if column.name not in columns:
            op.add_column("generation_jobs", column)
    existing = _indexes(bind, "generation_jobs")
    if "uq_generation_jobs_idempotency" not in existing:
        op.create_index("uq_generation_jobs_idempotency", "generation_jobs", ["workspace_id", "idempotency_key"],
                        unique=True)
    if "ix_generation_jobs_project_id" not in existing:
        op.create_index("ix_generation_jobs_project_id", "generation_jobs", ["project_id"])

    jobs = sa.table("generation_jobs", sa.column("id", sa.String), sa.column("status", sa.String),
                    sa.column("message", sa.String), sa.column("result_json", sa.JSON),
                    sa.column("project_id", sa.Integer))
    transitions = sa.table("state_transitions", sa.column("entity_type", sa.String), sa.column("entity_id", sa.String),
                           sa.column("from_state", sa.String), sa.column("to_state", sa.String),
                           sa.column("actor", sa.String), sa.column("reason", sa.Text),
                           sa.column("created_at", sa.DateTime))
    for row in bind.execute(sa.select(jobs.c.id, jobs.c.result_json).where(jobs.c.project_id.is_(None),
                                                                            jobs.c.result_json.isnot(None))).all():
        project = (row.result_json or {}).get("project_id") if isinstance(row.result_json, dict) else None
        if isinstance(project, int):
            bind.execute(jobs.update().where(jobs.c.id == row.id).values(project_id=project))
    reason = "Migration 0013: 'interrupted' is now 'recoverable' (stopped by a restart; never replayed automatically)"
    for (identifier,) in bind.execute(sa.select(jobs.c.id).where(jobs.c.status == "interrupted")).all():
        bind.execute(jobs.update().where(jobs.c.id == identifier, jobs.c.status == "interrupted")
                     .values(status="recoverable"))
        bind.execute(transitions.insert().values(entity_type="generation_job", entity_id=identifier,
                                                 from_state="interrupted", to_state="recoverable",
                                                 actor="system:migration-0013", reason=reason,
                                                 created_at=sa.func.current_timestamp()))

    if "uq_deployments_platform_release" not in _indexes(bind, "deployments"):
        duplicates = bind.exec_driver_sql(
            "SELECT commit_sha, started_at, COUNT(*) FROM deployments WHERE environment = 'platform' "
            "GROUP BY commit_sha, started_at HAVING COUNT(*) > 1").fetchall()
        if duplicates:
            listed = ", ".join(f"{sha} started {started} ({count} rows)" for sha, started, count in duplicates)
            raise RuntimeError("Duplicate platform release records must be reconciled before migration 0013 adds its "
                               f"unique index (nothing was deleted): {listed}")
        op.create_index("uq_deployments_platform_release", "deployments", ["environment", "commit_sha", "started_at"],
                        unique=True, sqlite_where=PLATFORM, postgresql_where=PLATFORM)


def downgrade():
    bind = op.get_bind()
    tables = _tables(bind)
    # Lifecycle history and release receipts are evidence: never drop recorded rows; restore the backup instead.
    for table in ["state_transitions", "release_requests", "validation_runs"]:
        if table in tables and bind.exec_driver_sql(f'SELECT COUNT(*) FROM "{table}"').scalar():
            raise RuntimeError(f"{table} holds lifecycle records; restore the pre-migration SQLite backup instead of "
                               "dropping them")
    states = {"recoverable": "interrupted", "validating": "interrupted", "awaiting_approval": "completed",
              "releasing": "completed"}
    for new, old in states.items():
        bind.exec_driver_sql(f"UPDATE generation_jobs SET status = '{old}' WHERE status = '{new}'")  # nosec B608
    if "uq_deployments_platform_release" in _indexes(bind, "deployments"):
        op.drop_index("uq_deployments_platform_release", table_name="deployments")
    inspector = sa.inspect(bind)
    indexes = {i["name"] for i in inspector.get_indexes("generation_jobs")}
    constraints = {c["name"] for c in inspector.get_unique_constraints("generation_jobs")}
    columns = {c["name"] for c in inspector.get_columns("generation_jobs")}
    with op.batch_alter_table("generation_jobs") as batch:
        # An upgraded database has unique indexes; a fresh install's create_all made a unique constraint.
        for name in ["uq_generation_jobs_idempotency", "ix_generation_jobs_project_id"]:
            if name in indexes:
                batch.drop_index(name)
            elif name in constraints:
                batch.drop_constraint(name, type_="unique")
        for name in ["idempotency_key", "request_hash", "project_id"]:
            if name in columns:
                batch.drop_column(name)
    if bind.dialect.name == "sqlite":
        bind.exec_driver_sql("DROP TRIGGER IF EXISTS state_transitions_no_update")
        bind.exec_driver_sql("DROP TRIGGER IF EXISTS state_transitions_no_delete")
    for table in ["release_requests", "validation_runs", "state_transitions"]:
        if table in tables:
            op.drop_table(table)
