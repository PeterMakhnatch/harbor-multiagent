import tomllib
from collections.abc import Iterable
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Annotated, Any, Self

import toml
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    Field,
    field_validator,
    model_validator,
)

from harbor.models.task.artifacts import (
    effective_artifact_service,
    normalize_artifact_entries,
    source_relative_path,
)
from harbor.models.task.config import ArtifactConfig


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("Must not be blank.")
    return value


def _path_text(value: str) -> str:
    _nonblank(value)
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("Path must not contain control characters.")
    return value


def _before_path(value: Any) -> Any:
    if isinstance(value, (str, Path)):
        _path_text(str(value))
    return value


def _artifact_path_key(value: str) -> PurePosixPath:
    _path_text(value)
    path = PurePosixPath(value)
    windows_path = PureWindowsPath(value)
    if (
        path.anchor == "//"
        or value.startswith("\\")
        or ("\\" in value and not windows_path.drive)
        or (windows_path.drive and not windows_path.is_absolute())
        or ".." in path.parts
        or ".." in windows_path.parts
        or any(PureWindowsPath(part).drive for part in windows_path.parts[1:])
        or not path.name
        or not windows_path.name
    ):
        raise ValueError(f"Invalid artifact path: {value!r}")
    return PurePosixPath(value.replace("\\", "/")) if windows_path.drive else path


def _unique_artifact_paths(values: Iterable[str]) -> set[PurePosixPath]:
    seen: set[PurePosixPath] = set()
    for value in values:
        key = _artifact_path_key(value)
        if key in seen:
            raise ValueError(f"Duplicate artifact path: {value!r}")
        seen.add(key)
    return seen


def _before_artifact_config(value: Any) -> Any:
    if isinstance(value, dict) and isinstance(value.get("destination"), str):
        _path_text(value["destination"])
    return value


NonBlank = Annotated[str, AfterValidator(_nonblank)]
PathText = Annotated[str, AfterValidator(_path_text)]
CompilePath = Annotated[Path, BeforeValidator(_before_path)]
CompileArtifact = Annotated[ArtifactConfig, BeforeValidator(_before_artifact_config)]


class CompileInstruction(BaseModel):
    """One instruction variant used to produce a compiled task."""

    text: NonBlank | None = Field(
        default=None,
        min_length=1,
        description="Inline instruction text for a generated task.",
    )
    path: CompilePath | None = Field(
        default=None,
        description="Markdown or text file containing task instructions.",
    )

    @model_validator(mode="after")
    def require_one_instruction_source(self) -> Self:
        if (self.text is None) == (self.path is None):
            raise ValueError("Exactly one of text or path is required.")
        return self


class CompileAutoVerifierConfig(BaseModel):
    """Generated verifier configuration for common compile workflows."""

    required_artifacts: list[str] | None = Field(
        default=None,
        description=(
            "Artifact paths that must exist after the agent runs. When omitted, "
            "the compiler should require every configured artifact."
        ),
    )
    reward_artifact: str | None = Field(
        default=None,
        description=(
            "Optional artifact path to promote to /logs/verifier/reward.json when "
            "verification succeeds. The file must be a JSON object mapping string "
            "keys to numbers so those keys appear as reward labels."
        ),
    )
    artifact_json_schemas: dict[str, CompilePath] = Field(
        default_factory=dict,
        description=(
            "Optional JSON schema files keyed by artifact path. This lets the "
            "compiler generate richer artifact validation later."
        ),
    )

    @model_validator(mode="after")
    def validate_unique_artifact_paths(self) -> Self:
        _unique_artifact_paths(self.required_artifacts or [])
        _unique_artifact_paths(self.artifact_json_schemas)
        if self.reward_artifact is not None:
            _artifact_path_key(self.reward_artifact)
        return self


class CompileEnvironment(BaseModel):
    """One environment variant used to produce compiled tasks."""

    path: CompilePath | None = Field(
        default=None,
        description="Optional environment directory to copy into the generated task.",
    )
    paths: list[PathText] = Field(
        default_factory=list,
        description=(
            "Files, directories, or glob patterns to copy into the compiled task "
            "environment."
        ),
    )
    docker_image: PathText = Field(
        default="ubuntu:latest",
        description="Docker image for this environment variant.",
    )
    workdir: PathText = Field(
        default="/app",
        description="Working directory for this environment variant.",
    )

    @model_validator(mode="after")
    def require_one_environment_source(self) -> Self:
        if self.path is not None and self.paths:
            raise ValueError("path and paths are mutually exclusive.")
        return self


class CompileVerifier(BaseModel):
    """One verifier variant used to produce compiled tasks."""

    path: CompilePath | None = Field(
        default=None,
        description="Optional tests directory or verifier path to include.",
    )
    auto_verifier: CompileAutoVerifierConfig | None = Field(
        default=None,
        description="Optional generated verifier for common artifact checks.",
    )

    @model_validator(mode="after")
    def require_one_verifier_source(self) -> Self:
        if (self.path is None) == (self.auto_verifier is None):
            raise ValueError("Exactly one of path or auto_verifier is required.")
        return self


class CompileConfig(BaseModel):
    """Configuration for compiling lightweight inputs into Harbor tasks."""

    schema_version: NonBlank = "1.0"
    dataset_name: NonBlank | None = Field(
        default=None,
        description="Optional name for the compiled dataset or task set.",
    )
    task_name_prefix: NonBlank | None = Field(
        default=None,
        description="Optional prefix for generated task names.",
    )
    output_dir: CompilePath | None = Field(
        default=None,
        description="Optional directory where compiled tasks should be written.",
    )
    instructions: list[CompileInstruction] = Field(
        default_factory=list,
        description="Instruction variants used to produce compiled tasks.",
    )
    task_template: CompilePath | None = Field(
        default=None,
        description="Default task template directory to use when compiling.",
    )
    artifacts: list[str | CompileArtifact] = Field(
        default_factory=list,
        description="Artifacts to collect from compiled task runs.",
    )
    environments: list[CompileEnvironment] = Field(
        default_factory=list,
        description=(
            "Environment variants to cross-product. When empty, the compiler "
            "should use the default CompileEnvironment."
        ),
    )
    verifiers: list[CompileVerifier] = Field(
        default_factory=list,
        description="Verifier variants to cross-product.",
    )

    @field_validator("instructions", mode="before")
    @classmethod
    def coerce_instruction_strings(cls, value: Any) -> Any:
        if isinstance(value, list):
            return [{"text": item} if isinstance(item, str) else item for item in value]
        return value

    @model_validator(mode="after")
    def validate_artifacts(self) -> Self:
        sources: dict[PurePosixPath, set[str]] = {}
        destinations: set[PurePosixPath] = set()
        for artifact in normalize_artifact_entries(self.artifacts):
            source = _artifact_path_key(artifact.source)
            services = sources.setdefault(source, set())
            service = effective_artifact_service(artifact)
            if service in services:
                raise ValueError(f"Duplicate artifact path: {source}")
            services.add(service)
            destination = artifact.destination
            if destination is not None:
                _artifact_path_key(destination)
                if (
                    PurePosixPath(destination).is_absolute()
                    or PureWindowsPath(destination).drive
                ):
                    raise ValueError("Artifact destination must be relative.")
            output = source_relative_path(destination or str(source))
            if output.parts[0] == "manifest.json":
                raise ValueError("Artifact destination must not shadow manifest.json.")
            if output in destinations:
                raise ValueError(f"Duplicate artifact destination: {output!s}")
            destinations.add(output)

        for verifier in self.verifiers:
            auto = verifier.auto_verifier
            if auto is None:
                continue
            known = sources.keys() | _unique_artifact_paths(
                auto.required_artifacts or []
            )
            if auto.reward_artifact is not None:
                known.add(_artifact_path_key(auto.reward_artifact))
            for key in auto.artifact_json_schemas:
                if _artifact_path_key(key) not in known:
                    raise ValueError(
                        f"Artifact schema key has no declared source: {key!r}"
                    )
        return self

    @classmethod
    def model_validate_toml(cls, toml_data: str) -> "CompileConfig":
        return cls.model_validate(tomllib.loads(toml_data))

    def model_dump_toml(self) -> str:
        data = self._without_none(self.model_dump(mode="json"))
        return toml.dumps(data)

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
