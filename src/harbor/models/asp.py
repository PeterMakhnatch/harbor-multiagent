"""ASP v0 connection data, independent of provider and credential lifetime.

Schema: https://github.com/kobe0938/harbor/blob/8ee7f0188b4c55aeca47d90b430da24bbbdbda89/asp/asp.schema.json
Harbor uses the connection object directly; no .asp.json file is required.
"""

import unicodedata
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)


class _ASPModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    @model_validator(mode="before")
    @classmethod
    def reject_explicit_null(cls, value: Any) -> Any:
        if isinstance(value, dict) and any(item is None for item in value.values()):
            raise ValueError("ASP optional fields must be omitted rather than null")
        return value

    @field_validator("*")
    @classmethod
    def reject_invalid_text(cls, value: Any, info: ValidationInfo) -> Any:
        if not isinstance(value, str):
            return value
        if not value.strip():
            raise ValueError("text fields must not be blank")
        if info.field_name != "host" and any(
            unicodedata.category(character) == "Cc" for character in value
        ):
            raise ValueError("text fields must not contain control characters")
        return value


class ASPIdentityFile(_ASPModel):
    file: str


class ASPIdentityEnv(_ASPModel):
    env: str


class ASPConnection(_ASPModel):
    host: str = Field(min_length=1)
    port: int = Field(default=22, ge=1, le=65535)
    user: str | None = Field(default=None, repr=False)
    identity: ASPIdentityFile | ASPIdentityEnv | None = Field(default=None, repr=False)
    host_key: str | None = None


class ASPConfig(_ASPModel):
    schema_url: str | None = Field(default=None, alias="$schema")
    version: Literal["0"]
    transport: Literal["ssh"]
    connection: ASPConnection
    workspace: str = Field(default="/", pattern=r"^/")
