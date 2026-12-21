import tomllib
from pathlib import Path

import pytest
from pydantic import ValidationError

from harbor.models.compile import (
    CompileAutoVerifierConfig,
    CompileConfig,
    CompileEnvironment,
    CompileInstruction,
    CompileVerifier,
)
from harbor.models.task.config import ArtifactConfig


@pytest.mark.parametrize("blank", ["", " ", "\t\n"])
@pytest.mark.parametrize(
    ("model", "field"),
    [
        (CompileInstruction, "path"),
        (CompileEnvironment, "path"),
        (CompileEnvironment, "docker_image"),
        (CompileEnvironment, "workdir"),
        (CompileVerifier, "path"),
        (CompileConfig, "output_dir"),
        (CompileConfig, "task_template"),
        (CompileConfig, "dataset_name"),
        (CompileConfig, "task_name_prefix"),
        (CompileConfig, "schema_version"),
        (CompileAutoVerifierConfig, "reward_artifact"),
    ],
)
def test_blank_compile_fields_are_rejected(model, field, blank):
    with pytest.raises(ValidationError, match="blank"):
        model.model_validate({field: blank})


@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
def test_blank_nested_fields_are_rejected(blank):
    for value in (
        {"instructions": [blank]},
        {"environments": [{"paths": ["valid/*.json", blank]}]},
        {"artifacts": [blank]},
        {"artifacts": [{"source": blank}]},
        {"artifacts": [{"source": "/app/result.json", "destination": blank}]},
        {"verifiers": [{"auto_verifier": {"required_artifacts": [blank]}}]},
    ):
        with pytest.raises(ValidationError):
            CompileConfig.model_validate(value)
    with pytest.raises(ValidationError):
        CompileAutoVerifierConfig.model_validate(
            {"artifact_json_schemas": {"/app/result.json": blank}}
        )


@pytest.mark.parametrize(
    "path",
    [
        ".",
        "/",
        "../result.json",
        "/app/../result.json",
        "a\\..\\result.json",
        "//server/result.json",
        "\\\\server\\share\\result.json",
        "C:result.json",
        "/app/result\n.json",
        "/app/result\x00.json",
    ],
)
def test_unsafe_artifact_paths_rejected_in_each_form(path):
    for value in (
        {"artifacts": [path]},
        {"artifacts": [{"source": path}]},
        {"verifiers": [{"auto_verifier": {"required_artifacts": [path]}}]},
        {"verifiers": [{"auto_verifier": {"reward_artifact": path}}]},
    ):
        with pytest.raises(ValidationError):
            CompileConfig.model_validate(value)
    with pytest.raises(ValidationError):
        CompileAutoVerifierConfig.model_validate(
            {"artifact_json_schemas": {path: "schema.json"}}
        )


@pytest.mark.parametrize(
    "destination",
    [
        "../out",
        "/out",
        "C:/out",
        "C:out",
        "other/C:/out",
        "\\\\server\\out",
        "./manifest.json",
        "manifest.json/out",
    ],
)
def test_unsafe_artifact_destinations_rejected(destination):
    with pytest.raises(ValidationError):
        CompileConfig.model_validate(
            {"artifacts": [{"source": "/app/result.json", "destination": destination}]}
        )


@pytest.mark.parametrize(
    "artifacts",
    [
        ["/app/result.json", "/app/result.json"],
        ["/app/result.json", {"source": "/app/./result.json", "destination": "other"}],
        ["/app/result.json", "app/result.json"],
        [
            "/app/result.json",
            {"source": "/other.json", "destination": "app/result.json"},
        ],
        [
            {"source": "/app/one.json", "destination": "reports/result.json"},
            {"source": "/app/two.json", "destination": "reports/./result.json"},
        ],
    ],
)
def test_duplicate_sources_or_destinations_are_rejected(artifacts):
    with pytest.raises(ValidationError, match="Duplicate artifact"):
        CompileConfig.model_validate({"artifacts": artifacts})


def test_separate_services_can_collect_the_same_path_to_distinct_destinations():
    artifacts = [
        ArtifactConfig(source="/var/log/output", service=name, destination=name)
        for name in ("frontend", "backend")
    ]
    assert CompileConfig.model_validate({"artifacts": artifacts}).artifacts == artifacts


def test_duplicate_auto_verifier_paths_rejected():
    with pytest.raises(ValidationError, match="Duplicate artifact path"):
        CompileAutoVerifierConfig(
            required_artifacts=["/app/result.json", "/app/./result.json"]
        )
    with pytest.raises(ValidationError, match="Duplicate artifact path"):
        CompileAutoVerifierConfig.model_validate(
            {
                "artifact_json_schemas": {
                    "/app/result.json": "a.json",
                    "/app//result.json": "b.json",
                }
            }
        )


@pytest.mark.parametrize("key", ["", "  ", 42, None])
def test_invalid_schema_mapping_keys_rejected(key):
    with pytest.raises(ValidationError):
        CompileAutoVerifierConfig.model_validate(
            {"artifact_json_schemas": {key: "schema.json"}}
        )


def test_auto_verifier_schema_keys_can_use_default_artifact_sources():
    config = CompileConfig.model_validate_toml(
        """
artifacts = ["/app/result.json"]

[[verifiers]]
[verifiers.auto_verifier.artifact_json_schemas]
"/app/result.json" = "schema.json"
"""
    )
    auto_verifier = config.verifiers[0].auto_verifier
    assert auto_verifier is not None
    assert auto_verifier.required_artifacts is None
    assert auto_verifier.artifact_json_schemas == {
        "/app/result.json": Path("schema.json")
    }


@pytest.mark.parametrize("key", ["unrelated.json", "report.json"])
def test_schema_keys_must_name_declared_sources_not_destinations(key):
    with pytest.raises(ValidationError, match="schema key has no declared source"):
        CompileConfig.model_validate(
            {
                "artifacts": [
                    {"source": "/app/report.json", "destination": "report.json"}
                ],
                "verifiers": [
                    {"auto_verifier": {"artifact_json_schemas": {key: "schema.json"}}}
                ],
            }
        )


def test_schema_keys_can_reference_collected_required_or_reward_artifacts(tmp_path):
    schema = tmp_path / "schema file.json"
    config = CompileConfig(
        output_dir=tmp_path / "output",
        task_template=Path("."),
        instructions=[CompileInstruction(path=tmp_path / "prompt.md")],
        environments=[
            CompileEnvironment(paths=[str(tmp_path / "*"), "relative/*.json"])
        ],
        artifacts=[
            ArtifactConfig(source="/app/report.json", destination="report.json"),
            ArtifactConfig(source="relative/file name.json"),
        ],
        verifiers=[
            CompileVerifier(path=tmp_path / "tests"),
            CompileVerifier(
                auto_verifier=CompileAutoVerifierConfig(
                    required_artifacts=["/app/result.json"],
                    reward_artifact="/app/reward.json",
                    artifact_json_schemas={
                        "/app/report.json": schema,
                        "/app/result.json": schema,
                        "/app/reward.json": schema,
                    },
                )
            ),
        ],
    )
    assert CompileConfig.model_validate_toml(config.model_dump_toml()) == config


@pytest.mark.parametrize(
    "data",
    [
        'output_dir = ""',
        'instructions = [" "]',
        '[[environments]]\npaths = [" "]',
        '[[verifiers]]\npath = ""',
        'artifacts = ["/app/x", "/app/./x"]',
        'artifacts = ["../outside"]',
        '[[verifiers]]\n[verifiers.auto_verifier.artifact_json_schemas]\n"" = "schema.json"',
        '[[verifiers]]\n[verifiers.auto_verifier.artifact_json_schemas]\n"/missing.json" = "schema.json"',
    ],
)
def test_toml_uses_same_validation(data):
    with pytest.raises(ValidationError):
        CompileConfig.model_validate_toml(data)


def test_malformed_toml_still_raises_parse_error():
    with pytest.raises(tomllib.TOMLDecodeError):
        CompileConfig.model_validate_toml("output_dir = [")
