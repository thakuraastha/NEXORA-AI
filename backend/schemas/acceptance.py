from typing import Any
from pydantic import BaseModel, Field


class HttpExpectation(BaseModel):
    method: str = Field(pattern=r"^(GET|POST|PUT|PATCH|DELETE)$")
    path: str = Field(min_length=1, max_length=200, pattern=r"^/[^\s?#]*$")
    status: int = Field(ge=200, le=499)
    request_json: dict[str, Any] | None = None
    expected_json: dict[str, Any] | None = None
