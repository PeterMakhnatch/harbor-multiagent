from enum import StrEnum
from keyword import iskeyword
from pathlib import Path
from typing import Any
from unicodedata import category

from pydantic import BaseModel, ConfigDict, Field, field_validator


class BridgeKind(StrEnum):
    ACP = "acp"


class BridgeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    kind: BridgeKind
    prompt_path: Path | None = None
    kwargs: dict[str, Any] = Field(default_factory=dict)

    @field_validator("prompt_path", mode="before")
    @classmethod
    def validate_prompt_path(cls, value: Any) -> Any:
        if value is not None:
            path = str(value)
            if not path.strip() or any(category(char) == "Cc" for char in path):
                raise ValueError("prompt_path must be non-blank and control-free")
            if not Path(path).name:
                raise ValueError("prompt_path must name a file")
        return value

    @field_validator("kwargs")
    @classmethod
    def validate_kwarg_identifiers(cls, value: dict[str, Any]) -> dict[str, Any]:
        for key in value:
            if not key.isidentifier() or iskeyword(key):
                raise ValueError("kwargs keys must be valid Python identifiers")
        return value
