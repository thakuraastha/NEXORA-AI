from typing import Literal
from pydantic import BaseModel, Field, StrictBool


class ProjectCreate(BaseModel):
    project_name: str = Field(pattern=r"^[a-z][a-z0-9-]{1,61}$")
    description: str = Field(default="", max_length=5000)
    prompt: str = Field(default="", max_length=12000)
    template: str = "fastapi-hello"


class GenerateRequest(ProjectCreate):
    model: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"^[a-zA-Z0-9._:/-]+$")
    prompt: str = Field(min_length=10, max_length=12000)
    plan_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    approved_additions: list[str] = Field(default_factory=list, max_length=10)
    scope_approved: StrictBool = False
    strategy: str = Field(default="custom", pattern=r"^(custom|starter)$")


class AnalyzeRequest(BaseModel):
    source: str = Field(max_length=200000)
    file_path: str = Field(default="app/main.py", max_length=200)
    project_id: int | None = None
    tools: bool = True


class LogRequest(BaseModel):
    log: str = Field(min_length=5, max_length=30000)
    project_id: int | None = None


class FixRequest(LogRequest):
    file_path: str = "requirements.txt"
    before: str = Field(default="", max_length=100000)
    # Reuse a diagnosis made for this same log instead of diagnosing again.
    diagnosis_id: int | None = None


class ApproveRequest(BaseModel):
    content_hash: str


class PublishRequest(ApproveRequest):
    branch: str = Field(default="nexora-review", pattern=r"^[a-zA-Z0-9_-]{1,60}$")


class TriggerRequest(BaseModel):
    project_id: int | None = None
    workflow: str = Field(default="ci.yml", pattern=r"^[a-zA-Z0-9_-]+\.yml$")


class RollbackRequest(BaseModel):
    reason: str = Field(min_length=5, max_length=1000)


class DeployRequest(BaseModel):
    image: str = Field(pattern=r"^ghcr\.io/[a-z0-9._/-]+:[a-f0-9]{40}$")
    project_id: int | None = None
    # Target release environment; production requires a staging pass of the same image digest.
    environment: Literal["staging", "production"] = "production"


class ProjectUpdate(BaseModel):
    project_name: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9-]{1,61}$")
    description: str | None = Field(default=None, max_length=5000)


class DeliveryApproval(BaseModel):
    commit_sha: str = Field(pattern=r"^[a-f0-9]{40}$")
    approved: StrictBool
    project_id: int | None = None
