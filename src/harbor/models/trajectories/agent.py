"""Agent configuration model for ATIF trajectories."""

from typing import Annotated, Any
from unicodedata import category

from pydantic import AfterValidator, BaseModel, Field


def _validate_identifier(value: str) -> str:
    if not value.strip() or any(category(char) == "Cc" for char in value):
        raise ValueError(
            "Identifier must be non-blank and contain no control characters"
        )
    return value


AtifIdentifier = Annotated[str, AfterValidator(_validate_identifier)]


class Agent(BaseModel):
    """Agent configuration."""

    name: AtifIdentifier = Field(
        default=...,
        description="The name of the agent system",
    )
    version: AtifIdentifier = Field(
        default=...,
        description="The version identifier of the agent system",
    )
    model_name: AtifIdentifier | None = Field(
        default=None,
        description="Default LLM model used for this trajectory",
    )
    tool_definitions: list[dict[str, Any]] | None = Field(
        default=None,
        description="Array of tool/function definitions available to the agent. Each element follows OpenAI's function calling schema.",
    )
    extra: dict[str, Any] | None = Field(
        default=None,
        description="Custom agent configuration details",
    )

    model_config = {"extra": "forbid"}
