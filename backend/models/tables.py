from datetime import datetime, timezone
from sqlalchemy import DDL, ForeignKey, JSON, String, Text, Index, UniqueConstraint, event, text
from sqlalchemy.orm import Mapped, mapped_column
from backend.core.database import Base


def now():
    return datetime.now(timezone.utc)


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(63))
    description: Mapped[str] = mapped_column(Text, default="")
    prompt: Mapped[str] = mapped_column(Text, default="")
    template: Mapped[str] = mapped_column(default="fastapi-hello")
    repository_url: Mapped[str] = mapped_column(default="")
    files: Mapped[dict] = mapped_column(JSON, default=dict)
    approved_hash: Mapped[str] = mapped_column(default="")
    created_at: Mapped[datetime] = mapped_column(default=now)
    workspace_id: Mapped[int] = mapped_column(default=1, server_default="1", index=True)


class CodeReview(Base):
    __tablename__ = "code_reviews"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"))
    file_path: Mapped[str]
    findings_json: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=now)


class PipelineRun(Base):
    __tablename__ = "pipeline_runs"
    __table_args__ = (Index("uq_pipeline_github_run", "github_run_id", unique=True, sqlite_where=text("github_run_id != ''"), postgresql_where=text("github_run_id != ''")),)
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"))
    github_run_id: Mapped[str] = mapped_column(default="")
    commit_sha: Mapped[str] = mapped_column(default="")
    image_reference: Mapped[str] = mapped_column(default="")
    status: Mapped[str] = mapped_column(default="requested")
    started_at: Mapped[datetime] = mapped_column(default=now)
    completed_at: Mapped[datetime | None]


class Deployment(Base):
    __tablename__ = "deployments"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"))
    namespace: Mapped[str]
    deployment_name: Mapped[str]
    image_reference: Mapped[str]
    revision: Mapped[str] = mapped_column(default="")
    status: Mapped[str]
    deployed_at: Mapped[datetime] = mapped_column(default=now)
    # Release environment (staging/production) and the digest the running pods resolved the image to.
    environment: Mapped[str] = mapped_column(String(16), default="production", server_default="production")
    image_digest: Mapped[str] = mapped_column(String(71), default="", server_default="")
    # Platform releases (environment "platform", written by deploy/gcp/deploy_on_vm.sh through
    # POST /api/platform-releases): the tested commit and when the deploy started; deployed_at is when it ended.
    commit_sha: Mapped[str] = mapped_column(String(40), default="", server_default="")
    started_at: Mapped[datetime | None] = mapped_column(default=None)


class Diagnosis(Base):
    __tablename__ = "diagnoses"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"))
    error_type: Mapped[str] = mapped_column(default="unknown")
    error_summary: Mapped[str]
    evidence_json: Mapped[dict] = mapped_column(JSON)
    suggested_fix: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(default=now)


class Incident(Base):
    """Incident memory: a failure, its diagnosed root cause, the fix tried, and verified outcomes.

    Retrieved by similarity when a new failure is diagnosed, so NEXORA learns which fixes worked.
    """

    __tablename__ = "incidents"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"))
    diagnosis_id: Mapped[int | None] = mapped_column(ForeignKey("diagnoses.id", ondelete="SET NULL"))
    source: Mapped[str] = mapped_column(default="diagnosis")
    signature: Mapped[str] = mapped_column(String(64), index=True)
    signal: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text)
    root_cause: Mapped[str] = mapped_column(Text, default="")
    fix_json: Mapped[dict] = mapped_column(JSON, default=dict)
    validation_status: Mapped[str] = mapped_column(default="not_run")
    deployment_status: Mapped[str] = mapped_column(default="not_deployed")
    resolution: Mapped[str] = mapped_column(Text, default="")
    occurrences: Mapped[int] = mapped_column(default=1)
    # Structured record (migration 0005): what failed, where, how bad, what evidence, how it ended.
    application: Mapped[str] = mapped_column(String(200), default="")
    severity: Mapped[str] = mapped_column(String(16), default="unknown")
    # Migration 0010: the evidence that set the severity (services.severity), for every source.
    severity_reason: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(String(64), default="unknown", index=True)
    confidence: Mapped[str] = mapped_column(String(32), default="")
    commit_sha: Mapped[str | None] = mapped_column(String(40))
    image_digest: Mapped[str | None] = mapped_column(String(300))
    deployment_version: Mapped[str | None] = mapped_column(String(64))
    metrics_json: Mapped[dict] = mapped_column(JSON, default=dict)
    events_json: Mapped[list] = mapped_column(JSON, default=list)
    recovery_seconds: Mapped[float | None] = mapped_column()
    lessons_learned: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(default=now)
    updated_at: Mapped[datetime] = mapped_column(default=now, onupdate=now)


class HealingRun(Base):
    """One self-healing attempt: detection, diagnosis, proposed remediation, isolated validation,
    human approval and the verified redeployment outcome."""

    __tablename__ = "healing_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    incident_id: Mapped[int | None] = mapped_column(ForeignKey("incidents.id", ondelete="SET NULL"))
    trigger: Mapped[str] = mapped_column(default="alert")
    fingerprint: Mapped[str] = mapped_column(String(64), index=True)
    namespace: Mapped[str]
    deployment: Mapped[str]
    alert: Mapped[str] = mapped_column(default="")
    status: Mapped[str] = mapped_column(default="detected", index=True)
    message: Mapped[str] = mapped_column(Text, default="")
    evidence_json: Mapped[dict] = mapped_column(JSON, default=dict)
    plan_json: Mapped[dict] = mapped_column(JSON, default=dict)
    validation_json: Mapped[dict] = mapped_column(JSON, default=dict)
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    approved_by: Mapped[str] = mapped_column(default="")
    detected_at: Mapped[datetime] = mapped_column(default=now)
    diagnosed_at: Mapped[datetime | None] = mapped_column(default=None)
    validated_at: Mapped[datetime | None] = mapped_column(default=None)
    resolved_at: Mapped[datetime | None] = mapped_column(default=None)
    updated_at: Mapped[datetime] = mapped_column(default=now, onupdate=now)


class OperationalEvent(Base):
    """One deduplicated operational signal: a watchdog finding or an Alertmanager alert.

    key deduplicates repeats of the same signal; correlation_key groups related signals about one
    workload into a single incident, so it is diagnosed and recovered once.
    """

    __tablename__ = "operational_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(96))
    key: Mapped[str] = mapped_column(String(64), index=True)
    correlation_key: Mapped[str] = mapped_column(String(200), index=True)
    severity: Mapped[str] = mapped_column(String(16), default="warning")
    status: Mapped[str] = mapped_column(String(16), default="firing", index=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    labels_json: Mapped[dict] = mapped_column(JSON, default=dict)
    evidence_json: Mapped[dict] = mapped_column(JSON, default=dict)
    occurrences: Mapped[int] = mapped_column(default=1)
    attempts: Mapped[int] = mapped_column(default=0)
    recovery_level: Mapped[int] = mapped_column(default=0)
    recovery_log: Mapped[list] = mapped_column(JSON, default=list)
    incident_id: Mapped[int | None] = mapped_column(ForeignKey("incidents.id", ondelete="SET NULL"))
    healing_run_id: Mapped[int | None] = mapped_column(ForeignKey("healing_runs.id", ondelete="SET NULL"))
    started_at: Mapped[datetime] = mapped_column(default=now)
    first_seen: Mapped[datetime] = mapped_column(default=now)
    last_seen: Mapped[datetime] = mapped_column(default=now)
    next_attempt_at: Mapped[datetime | None] = mapped_column(default=None)
    resolved_at: Mapped[datetime | None] = mapped_column(default=None)


class Heartbeat(Base):
    """Liveness of a supervised activity (backup, worker, watchdog) against its own deadline."""

    __tablename__ = "heartbeats"
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="ok")
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    deadline_seconds: Mapped[int] = mapped_column(default=600)
    last_seen: Mapped[datetime] = mapped_column(default=now)



class PlatformSetting(Base):
    """An operator-set runtime setting that must survive a backend restart (e.g. the research baseline)."""

    __tablename__ = "platform_settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(200))
    updated_by: Mapped[str] = mapped_column(String(64), default="")
    updated_at: Mapped[datetime] = mapped_column(default=now, onupdate=now)

class VulnerabilityScan(Base):
    """Summary of one image vulnerability scan (counts by severity and the top finding IDs).

    Bounded history: only the most recently recorded scans are kept (see services.scan_history).
    """

    __tablename__ = "vulnerability_scans"
    __table_args__ = (UniqueConstraint("image_digest", "scanned_at", name="uq_vulnerability_scans_image_digest_scanned_at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    image: Mapped[str] = mapped_column(String(300))
    image_digest: Mapped[str] = mapped_column(String(71), index=True)
    source: Mapped[str] = mapped_column(String(32))
    scanner: Mapped[str] = mapped_column(String(64), default="")
    scanned_at: Mapped[datetime] = mapped_column(index=True)
    counts_json: Mapped[dict] = mapped_column(JSON, default=dict)
    top_findings_json: Mapped[list] = mapped_column(JSON, default=list)
    recorded_by: Mapped[str] = mapped_column(String(64), default="")
    received_at: Mapped[datetime] = mapped_column(default=now)


class RollbackEvent(Base):
    __tablename__ = "rollback_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    deployment_id: Mapped[int | None] = mapped_column(ForeignKey("deployments.id"))
    deployment_name: Mapped[str]
    failed_revision: Mapped[str]
    restored_revision: Mapped[str] = mapped_column(default="")
    reason: Mapped[str]
    status: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=now)


class GenerationJob(Base):
    __tablename__ = "generation_jobs"
    id: Mapped[str] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(default="queued")
    request_json: Mapped[dict] = mapped_column(JSON)
    result_json: Mapped[dict | None] = mapped_column(JSON)
    message: Mapped[str] = mapped_column(default="Queued")
    created_at: Mapped[datetime] = mapped_column(default=now)
    updated_at: Mapped[datetime] = mapped_column(default=now)
    workspace_id: Mapped[int] = mapped_column(default=1, server_default="1", index=True)


class GenerationPlan(Base):
    __tablename__ = "generation_plans"
    id: Mapped[str] = mapped_column(primary_key=True)
    request_json: Mapped[dict] = mapped_column(JSON)
    plan: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=now)
    workspace_id: Mapped[int] = mapped_column(default=1, server_default="1", index=True)


class ArtifactCheck(Base):
    __tablename__ = "artifact_checks"
    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    content_hash: Mapped[str] = mapped_column(index=True)
    kind: Mapped[str]
    result: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=now)


class TraceSpan(Base):
    __tablename__ = "trace_spans"
    id: Mapped[int] = mapped_column(primary_key=True)
    trace_id: Mapped[str] = mapped_column(index=True)
    span_id: Mapped[str]
    operation: Mapped[str]
    outcome: Mapped[str]
    duration_seconds: Mapped[float]
    created_at: Mapped[datetime] = mapped_column(default=now, index=True)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    actor: Mapped[str]
    role: Mapped[str]
    action: Mapped[str]
    resource: Mapped[str]
    outcome: Mapped[str]
    trace_id: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=now)


class OperationReceipt(Base):
    __tablename__ = "operation_receipts"
    id: Mapped[str] = mapped_column(primary_key=True)
    result: Mapped[dict] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(default=now)


class DeadScan(Base):
    __tablename__ = "dead_scans"
    id: Mapped[str] = mapped_column(primary_key=True)
    source_key: Mapped[str] = mapped_column(index=True)
    configuration: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(default="queued")
    progress: Mapped[dict] = mapped_column(JSON, default=dict)
    provenance: Mapped[dict] = mapped_column(JSON, default=dict)
    sources: Mapped[dict] = mapped_column(JSON, default=dict)
    analysis: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(default="")
    created_at: Mapped[datetime] = mapped_column(default=now)
    completed_at: Mapped[datetime | None]


class DeadFinding(Base):
    __tablename__ = "dead_findings"
    id: Mapped[str] = mapped_column(primary_key=True)
    source_key: Mapped[str] = mapped_column(index=True)
    symbol_identity: Mapped[str]
    status: Mapped[str] = mapped_column(default="open")
    owner: Mapped[str] = mapped_column(default="")
    resolution: Mapped[str] = mapped_column(default="")
    first_seen: Mapped[datetime] = mapped_column(default=now)
    last_seen: Mapped[datetime] = mapped_column(default=now)


class DeadOccurrence(Base):
    __tablename__ = "dead_occurrences"
    id: Mapped[str] = mapped_column(primary_key=True)
    scan_id: Mapped[str] = mapped_column(ForeignKey("dead_scans.id"), index=True)
    finding_id: Mapped[str] = mapped_column(ForeignKey("dead_findings.id"), index=True)
    evidence: Mapped[dict] = mapped_column(JSON)


class DeadReviewEvent(Base):
    __tablename__ = "dead_review_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    finding_id: Mapped[str] = mapped_column(ForeignKey("dead_findings.id"), index=True)
    actor: Mapped[str]
    status: Mapped[str]
    reason: Mapped[str]
    owner: Mapped[str] = mapped_column(default="")
    created_at: Mapped[datetime] = mapped_column(default=now)


class DeadPatch(Base):
    __tablename__ = "dead_patches"
    id: Mapped[str] = mapped_column(primary_key=True)
    scan_id: Mapped[str] = mapped_column(ForeignKey("dead_scans.id"), index=True)
    finding_ids: Mapped[list] = mapped_column(JSON)
    diff: Mapped[str] = mapped_column(Text)
    modified_files: Mapped[dict] = mapped_column(JSON)
    validation: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=now)


class GitHubConnection(Base):
    __tablename__ = "github_connections"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    repository: Mapped[str] = mapped_column(String(220))
    default_branch: Mapped[str] = mapped_column(String(200))
    credential_ref: Mapped[str] = mapped_column(String(40))
    account: Mapped[str] = mapped_column(String(100), default="")
    permissions: Mapped[dict] = mapped_column(JSON, default=dict)
    created_by: Mapped[str] = mapped_column(String(100), default="")
    created_at: Mapped[datetime] = mapped_column(default=now)


class GitHubAccount(Base):
    """One personal GitHub account per NEXORA user. The token itself never lives in SQLite."""

    __tablename__ = "github_accounts"
    # Deterministic per owner, so reconnecting revives connections made through this account.
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    owner: Mapped[str] = mapped_column(String(100), unique=True)
    login: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(200), default="")
    html_url: Mapped[str] = mapped_column(String(300))
    avatar_url: Mapped[str] = mapped_column(String(300), default="")
    scopes: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(default=now)


class ProjectGitHubBinding(Base):
    __tablename__ = "project_github_bindings"
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    connection_id: Mapped[str] = mapped_column(ForeignKey("github_connections.id"))


class RepositoryChange(Base):
    __tablename__ = "repository_changes"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    connection_id: Mapped[str] = mapped_column(ForeignKey("github_connections.id"))
    base_branch: Mapped[str] = mapped_column(String(200))
    base_commit: Mapped[str] = mapped_column(String(64))
    files: Mapped[dict] = mapped_column(JSON)
    before_files: Mapped[dict] = mapped_column(JSON)
    diff: Mapped[str] = mapped_column(Text)
    approval_hash: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(default="review_required")
    pull_request_url: Mapped[str] = mapped_column(default="")
    publication_commit: Mapped[str] = mapped_column(default="")
    branch: Mapped[str] = mapped_column(default="")
    approved_by: Mapped[str] = mapped_column(default="")
    created_at: Mapped[datetime] = mapped_column(default=now)


class DeadCodeRepositoryPublication(Base):
    __tablename__ = "dead_code_repository_publications"
    patch_id: Mapped[str] = mapped_column(ForeignKey("dead_patches.id"), primary_key=True)
    change_id: Mapped[str] = mapped_column(ForeignKey("repository_changes.id"))


class User(Base):
    """A NEXORA account. The platform owner is the pre-existing ``local-admin`` identity."""

    __tablename__ = "users"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(40), unique=True)
    platform_owner: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=now)
    disabled_at: Mapped[datetime | None] = mapped_column(default=None)


class Workspace(Base):
    __tablename__ = "workspaces"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    owner_user_id: Mapped[int | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(default=now)


class WorkspaceMember(Base):
    __tablename__ = "workspace_members"
    __table_args__ = (UniqueConstraint("workspace_id", "user_id", name="uq_workspace_member"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(index=True)
    user_id: Mapped[int] = mapped_column(index=True)
    role: Mapped[str] = mapped_column(String(16))  # admin / developer / viewer
    created_at: Mapped[datetime] = mapped_column(default=now)


class AccessToken(Base):
    """Personal access token. Only its SHA-256 is stored; the value is shown once at creation."""

    __tablename__ = "access_tokens"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(index=True)
    workspace_id: Mapped[int] = mapped_column(index=True)
    name: Mapped[str] = mapped_column(String(60))
    prefix: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    scope: Mapped[str] = mapped_column(String(16), default="full")  # full / read
    created_at: Mapped[datetime] = mapped_column(default=now)
    expires_at: Mapped[datetime | None] = mapped_column(default=None)
    last_used_at: Mapped[datetime | None] = mapped_column(default=None)
    revoked_at: Mapped[datetime | None] = mapped_column(default=None)


class ApprovalRecord(Base):
    """Append-only evidence that an identified approver authorised one exact artifact (migration 0012).

    subject_type / subject_id name what was approved: ``project_source`` (a project id; content_hash is the
    source hash), ``release`` (``<environment>/<deployment>``; binds a source approval to the commit and the
    image digest a release resolved), ``delivery`` (a GitHub delivery id) or ``healing_run`` (a run id;
    content_hash is the validated plan hash). parent_id links a release binding to the source approval it
    narrows. use_key is set for single-use subjects (a delivery or a healing run is approved at most once).
    Rows are never updated or deleted: the ORM refuses it below and SQLite triggers refuse it in the database.
    """

    __tablename__ = "approval_records"
    __table_args__ = (Index("ix_approval_records_subject", "subject_type", "subject_id"),
                      UniqueConstraint("use_key", name="uq_approval_records_use_key"),
                      {"sqlite_autoincrement": True})
    id: Mapped[int] = mapped_column(primary_key=True)
    subject_type: Mapped[str] = mapped_column(String(32))
    subject_id: Mapped[str] = mapped_column(String(120))
    workspace_id: Mapped[int | None] = mapped_column(default=None)
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    source_revision: Mapped[str] = mapped_column(String(40), default="")
    image_digest: Mapped[str | None] = mapped_column(String(71), default=None)
    approver: Mapped[str] = mapped_column(String(100))
    approver_role: Mapped[str] = mapped_column(String(16))
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("approval_records.id"), default=None, index=True)
    use_key: Mapped[str | None] = mapped_column(String(120), default=None)
    reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(default=now)


class ImmutableRecordError(RuntimeError):
    pass


@event.listens_for(ApprovalRecord, "before_update")
def _approval_update(mapper, connection, target):
    raise ImmutableRecordError("Approval records are append-only; record a new approval instead")


@event.listens_for(ApprovalRecord, "before_delete")
def _approval_delete(mapper, connection, target):
    raise ImmutableRecordError("Approval records are append-only and cannot be deleted")


# The same rule in the database, for writes that bypass the ORM unit of work (bulk UPDATE/DELETE, raw SQL).
APPROVAL_TRIGGERS = [
    "CREATE TRIGGER IF NOT EXISTS approval_records_no_update BEFORE UPDATE ON approval_records "
    "BEGIN SELECT RAISE(ABORT, 'approval records are append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS approval_records_no_delete BEFORE DELETE ON approval_records "
    "BEGIN SELECT RAISE(ABORT, 'approval records are append-only'); END",
]
for _statement in APPROVAL_TRIGGERS:
    event.listen(ApprovalRecord.__table__, "after_create", DDL(_statement).execute_if(dialect="sqlite"))


# Rows owned by a workspace: every ORM query on these is limited to the request's workspace.
TENANT_MODELS = (Project, GenerationJob, GenerationPlan)
