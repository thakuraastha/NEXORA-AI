from typing import Literal
from pydantic import BaseModel, Field, model_validator
from backend.core.security import safe_path

STATUSES = ["open", "under_review", "confirmed_unused", "false_positive", "suppressed", "removal_proposed", "resolved"]


class ScanRequest(BaseModel):
    mode: Literal["workspace", "project", "upload", "github"] = "workspace"
    directory: str = Field(default="backend", max_length=300)
    project_id: int | None = None
    connection_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    label: str = Field(default="uploaded-source", pattern=r"^[a-zA-Z0-9_-]{1,60}$")
    files: dict[str, str] = Field(default_factory=dict)
    branch: str = Field(default="main", pattern=r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,100}$")
    ignore: list[str] = Field(default_factory=list, max_length=40)
    entry_points: list[str] = Field(default_factory=list, max_length=100)
    public_api: bool = True
    include_tests: bool = False

    @model_validator(mode="after")
    def bounded(self):
        if self.mode == "project" and self.project_id is None:
            raise ValueError("Choose a saved project")
        if self.mode == "upload" and not self.files:
            raise ValueError("Provide source files")
        if self.mode != "upload" and self.files:
            raise ValueError("File uploads require upload mode")
        if len(self.files) > 100 or sum(len(s.encode()) for s in self.files.values()) > 5_000_000:
            raise ValueError("Upload exceeds source limits")
        for path, source in self.files.items():
            safe_path(path)
            if any(ord(char) < 32 for char in path):
                raise ValueError("Control characters are not allowed in source paths")
            if not path.endswith(".py") or len(source.encode()) > 500_000:
                raise ValueError("Upload bounded Python files only")
        if (
            ".." in self.branch
            or self.branch.endswith("/")
            or any(len(v) > 300 for v in [*self.ignore, *self.entry_points])
        ):
            raise ValueError("Invalid branch or scan configuration")
        return self


class ReviewRequest(BaseModel):
    status: Literal[
        "open", "under_review", "confirmed_unused", "false_positive", "suppressed", "removal_proposed", "resolved"
    ]
    reason: str = Field(min_length=5, max_length=4000)
    owner: str = Field(default="", max_length=100)


class PatchRequest(BaseModel):
    finding_ids: list[str] = Field(min_length=1, max_length=30)
