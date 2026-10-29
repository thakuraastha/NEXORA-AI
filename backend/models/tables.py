from datetime import datetime, timezone
from sqlalchemy import ForeignKey, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from backend.core.database import Base


def now():
    return datetime.now(timezone.utc)


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(63))
    description: Mapped[str] = mapped_column(Text, default="")
    prompt: Mapped[str] = mapped_column(Text, default="")
    template: Mapped[str] = mapped_column(default="fastapi-hello")
    repository_url: Mapped[str] = mapped_column(default="")
    files: Mapped[dict] = mapped_column(JSON, default=dict)
    approved_hash: Mapped[str] = mapped_column(default="")
    created_at: Mapped[datetime] = mapped_column(default=now)


class CodeReview(Base):
    __tablename__ = "code_reviews"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id"))
    file_path: Mapped[str]
    findings_json: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=now)


class PipelineRun(Base):
    __tablename__ = "pipeline_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id"))
    github_run_id: Mapped[str] = mapped_column(default="")
    commit_sha: Mapped[str] = mapped_column(default="")
    image_reference: Mapped[str] = mapped_column(default="")
    status: Mapped[str] = mapped_column(default="requested")
    started_at: Mapped[datetime] = mapped_column(default=now)
    completed_at: Mapped[datetime | None]


class Deployment(Base):
    __tablename__ = "deployments"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id"))
    namespace: Mapped[str]
    deployment_name: Mapped[str]
    image_reference: Mapped[str]
    revision: Mapped[str] = mapped_column(default="")
    status: Mapped[str]
    deployed_at: Mapped[datetime] = mapped_column(default=now)


class Diagnosis(Base):
    __tablename__ = "diagnoses"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id"))
    error_type: Mapped[str] = mapped_column(default="unknown")
    error_summary: Mapped[str]
    evidence_json: Mapped[dict] = mapped_column(JSON)
    suggested_fix: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(default=now)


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
