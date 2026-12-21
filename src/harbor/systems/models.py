from typing import Any

from pydantic import BaseModel, Field

from harbor.models.agent.context import AgentContext
from harbor.models.trial.result import AgentInfo


class Endpoint(BaseModel):
    url: str
    protocol: str = "http"
    metadata: dict[str, Any] = Field(default_factory=dict)


class ServiceAccess(BaseModel):
    service: str
    endpoints: dict[str, Endpoint] = Field(default_factory=dict)
    env: dict[str, str] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ServiceConfig(BaseModel):
    name: str
    import_path: str
    kwargs: dict[str, Any] = Field(default_factory=dict)


class SystemConfig(BaseModel):
    name: str = "single"
    import_path: str | None = None
    kwargs: dict[str, Any] = Field(default_factory=dict)
    services: list[ServiceConfig] = Field(default_factory=list)


class SystemInfo(BaseModel):
    name: str
    version: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class AgentRecord(BaseModel):
    name: str
    role: str | None = None
    trajectory_path: str
    agent_info: AgentInfo | None = None
    agent_result: AgentContext | None = None


class SystemResult(BaseModel):
    agents: dict[str, AgentRecord] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ServiceSnapshotRecord(BaseModel):
    service: str
    files: dict[str, str] = Field(default_factory=dict)
    byte_counts: dict[str, int] = Field(default_factory=dict)
