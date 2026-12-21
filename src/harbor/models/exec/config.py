from collections.abc import Callable, Mapping
from io import StringIO
from pathlib import Path, PurePath, PureWindowsPath
import tomllib
from typing import Any, Self
from unicodedata import category

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from harbor.models.compile import CompileConfig, CompileInstruction, CompileVerifier
from harbor.models.job.config import JobConfig, RetryConfig
from harbor.models.metric.config import MetricConfig
from harbor.models.task.config import ArtifactConfig
from harbor.models.trial.config import AgentConfig, EnvironmentConfig, VerifierConfig


def _field(data: Any, name: str) -> Any:
    if isinstance(data, Mapping):
        return data.get(name)
    if isinstance(data, BaseModel):
        return getattr(data, name, None)
    return None


def _replace_field(data: Any, name: str, value: Any) -> Any:
    if value is _field(data, name):
        return data
    if isinstance(data, BaseModel):
        return data.model_copy(update={name: value})
    return {**data, name: value}


def _validate_items(data: Any, name: str, validate: Callable[[Any], Any]) -> Any:
    items = _field(data, name)
    if isinstance(items, (str, bytes, bytearray, Mapping)):
        return data
    try:
        iterator = iter(items)
    except TypeError:
        return data
    if not isinstance(items, (list, tuple)):
        return _replace_field(data, name, tuple(validate(item) for item in iterator))
    updated = None
    for index, item in enumerate(iterator):
        checked = validate(item)
        if checked is not item:
            if updated is None:
                updated = list(items)
            updated[index] = checked
    if updated is None:
        return data
    return _replace_field(
        data, name, updated if isinstance(items, list) else tuple(updated)
    )


def _validate_text(value: Any, field: str, *, component: bool = False) -> Any:
    text = str(value) if isinstance(value, PurePath) else value
    if isinstance(text, (bytes, bytearray)):
        text = text.decode()
    if not isinstance(text, str):
        return value
    if not text.strip() or any(category(char) == "Cc" for char in text):
        raise ValueError(f"{field} must not be blank or contain control characters.")
    if component and (
        text.strip() in {".", ".."}
        or "/" in text
        or "\\" in text
        or PureWindowsPath(text).drive
    ):
        raise ValueError(f"{field} must be a single directory name.")
    return value


def _validate_fields(data: Any, *names: str, component: bool = False) -> None:
    for name in names:
        _validate_text(_field(data, name), name, component=component)


def _validate_instruction(instruction: Any) -> Any:
    if isinstance(instruction, str):
        _validate_text(instruction, "instruction.text")
    else:
        _validate_fields(instruction, "text", "path")
    return instruction


def _validate_artifact(artifact: Any) -> Any:
    if isinstance(artifact, (str, bytes, bytearray)):
        return _validate_text(artifact, "artifact")
    _validate_fields(artifact, "source", "destination")
    return _validate_items(
        artifact, "exclude", lambda pattern: _validate_text(pattern, "artifact.exclude")
    )


def _validate_environment(environment: Any) -> Any:
    _validate_fields(environment, "path", "workdir", "docker_image")
    return _validate_items(
        environment, "paths", lambda path: _validate_text(path, "environment.paths")
    )


def _validate_verifier(verifier: Any) -> Any:
    _validate_fields(verifier, "path")
    auto = _field(verifier, "auto_verifier")
    _validate_fields(auto, "reward_artifact")
    schemas = _field(auto, "artifact_json_schemas")
    if isinstance(schemas, Mapping):
        for artifact, path in schemas.items():
            _validate_text(artifact, "artifact_json_schemas key")
            _validate_text(path, "artifact_json_schemas path")
    auto = _validate_items(
        auto,
        "required_artifacts",
        lambda path: _validate_text(path, "required_artifacts"),
    )
    return _replace_field(verifier, "auto_verifier", auto)


class ExecJobConfig(BaseModel):
    """Job settings for running agents over a phase's compiled task set."""

    model_config = ConfigDict(extra="forbid")

    job_name: str | None = Field(
        default=None,
        description="Optional job name for this phase's Harbor job.",
    )
    jobs_dir: Path | None = Field(
        default=None,
        description="Optional directory where this phase's Harbor job is written.",
    )
    n_attempts: int = Field(default=1, ge=1)
    n_concurrent_trials: int = Field(default=4, ge=1)
    quiet: bool = False
    retry: RetryConfig = Field(default_factory=RetryConfig)
    environment: EnvironmentConfig = Field(default_factory=EnvironmentConfig)
    verifier: VerifierConfig = Field(default_factory=VerifierConfig)
    metrics: list[MetricConfig] = Field(default_factory=list)
    agents: list[AgentConfig] = Field(default_factory=lambda: [AgentConfig()])

    @model_validator(mode="before")
    @classmethod
    def validate_job_paths(cls, data: Any) -> Any:
        _validate_fields(data, "job_name", component=True)
        _validate_fields(data, "jobs_dir")
        return data

    @model_validator(mode="after")
    def validate_agent_concurrency(self) -> Self:
        JobConfig(
            agents=self.agents,
            n_concurrent_trials=self.n_concurrent_trials,
        )
        return self


class ExecMapConfig(BaseModel):
    """Map phase configuration: compile many tasks, then create a Harbor job."""

    model_config = ConfigDict(extra="forbid")

    compile: CompileConfig
    job: ExecJobConfig = Field(default_factory=ExecJobConfig)

    @field_validator("compile", mode="before")
    @classmethod
    def validate_compile(cls, data: Any) -> Any:
        _validate_fields(data, "task_name_prefix", "dataset_name", component=True)
        _validate_fields(data, "schema_version", "output_dir", "task_template")
        data = _validate_items(data, "artifacts", _validate_artifact)
        data = _validate_items(data, "instructions", _validate_instruction)
        data = _validate_items(data, "environments", _validate_environment)
        return _validate_items(data, "verifiers", _validate_verifier)


class ExecReduceEnvironment(BaseModel):
    """Reducer task environment without explicit inputs.

    The exec runner injects prior map artifacts as reducer inputs.
    """

    model_config = ConfigDict(extra="forbid")

    docker_image: str = Field(
        default="ubuntu:latest",
        description="Docker image for the reducer task environment.",
    )
    workdir: str = Field(
        default="/app",
        description="Working directory for the reducer task environment.",
    )


class ExecReduceTaskConfig(BaseModel):
    """Single reducer task compiled from implicit map artifact inputs."""

    model_config = ConfigDict(extra="forbid")

    task_name: str = Field(
        default="reduce",
        min_length=1,
        description="Name for the single compiled reducer task.",
    )
    output_dir: Path = Field(
        description="Directory where the compiled reducer task should be written.",
    )
    task_template: Path | None = Field(
        default=None,
        description="Optional task template directory to use for the reducer task.",
    )
    instruction: CompileInstruction
    artifacts: list[str | ArtifactConfig] = Field(default_factory=list)
    environment: ExecReduceEnvironment = Field(default_factory=ExecReduceEnvironment)
    verifier: CompileVerifier | None = None

    @model_validator(mode="before")
    @classmethod
    def validate_task_paths(cls, data: Any) -> Any:
        _validate_fields(data, "task_name", component=True)
        _validate_fields(data, "output_dir", "task_template")
        _validate_instruction(_field(data, "instruction"))
        data = _validate_items(data, "artifacts", _validate_artifact)
        _validate_fields(_field(data, "environment"), "workdir", "docker_image")
        return _replace_field(
            data, "verifier", _validate_verifier(_field(data, "verifier"))
        )


class ExecReduceConfig(BaseModel):
    """Reduce phase configuration: compile one reducer task, then create a job."""

    model_config = ConfigDict(extra="forbid")

    task: ExecReduceTaskConfig
    job: ExecJobConfig = Field(default_factory=ExecJobConfig)


class ExecConfig(BaseModel):
    """Configuration for `harbor exec` compile/job/reduce workflows."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    map: ExecMapConfig
    reduce: ExecReduceConfig | None = None

    @field_validator("schema_version")
    @classmethod
    def validate_schema_version(cls, value: str) -> str:
        _validate_text(value, "schema_version")
        return value

    @model_validator(mode="after")
    def reduce_requires_map_artifacts(self) -> Self:
        if self.reduce is not None and not self.map.compile.artifacts:
            raise ValueError(
                "reduce requires map.compile.artifacts so prior map artifacts can "
                "be used as implicit reducer inputs."
            )
        return self

    @classmethod
    def model_validate_yaml(cls, yaml_data: str) -> "ExecConfig":
        return cls.model_validate(yaml.safe_load(yaml_data))

    @classmethod
    def model_validate_toml(cls, toml_data: str) -> "ExecConfig":
        return cls.model_validate(tomllib.loads(toml_data))

    def model_dump_yaml(self) -> str:
        data = self._without_none(self.model_dump(mode="json"))
        stream = StringIO()
        yaml.safe_dump(data, stream, sort_keys=False)
        return stream.getvalue()

    @classmethod
    def _without_none(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: cls._without_none(item)
                for key, item in value.items()
                if item is not None
            }
        if isinstance(value, list):
            return [cls._without_none(item) for item in value]
        return value
