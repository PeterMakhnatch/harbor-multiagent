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
from harbor.models.exec import (
    ExecConfig,
    ExecJobConfig,
    ExecMapConfig,
    ExecReduceConfig,
    ExecReduceEnvironment,
    ExecReduceTaskConfig,
)
from harbor.models.task.config import ArtifactConfig
from harbor.models.trial.config import AgentConfig, EnvironmentConfig


def test_exec_job_config_reuses_job_execution_configs():
    config = ExecJobConfig.model_validate(
        {
            "job_name": "map-job",
            "jobs_dir": "jobs/map",
            "n_attempts": 2,
            "n_concurrent_trials": 8,
            "quiet": True,
            "agents": [
                {
                    "name": "claude-code",
                    "model_name": "claude-sonnet-4-6",
                    "n_concurrent": 4,
                    "env": {"FOO": "bar"},
                }
            ],
            "environment": {"type": "docker", "kwargs": {"force_build": False}},
            "verifier": {"disable": True},
        }
    )

    assert config.job_name == "map-job"
    assert config.jobs_dir == Path("jobs/map")
    assert config.n_attempts == 2
    assert config.n_concurrent_trials == 8
    assert config.quiet is True
    assert config.agents == [
        AgentConfig(
            name="claude-code",
            model_name="claude-sonnet-4-6",
            n_concurrent=4,
            env={"FOO": "bar"},
        )
    ]
    assert config.environment == EnvironmentConfig(
        type="docker", kwargs={"force_build": False}
    )
    assert config.verifier.disable is True


def test_exec_job_config_rejects_job_source_fields():
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ExecJobConfig.model_validate({"tasks": [{"path": "tasks/foo"}]})

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ExecJobConfig.model_validate({"datasets": [{"path": "tasks"}]})

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ExecJobConfig.model_validate({"artifacts": ["/app/result.json"]})


def test_exec_job_config_rejects_timeout_multiplier_fields():
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ExecJobConfig.model_validate({"timeout_multiplier": 2.0})

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ExecJobConfig.model_validate({"agent_timeout_multiplier": 2.0})

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ExecJobConfig.model_validate({"verifier_timeout_multiplier": 2.0})

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ExecJobConfig.model_validate({"agent_setup_timeout_multiplier": 2.0})

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ExecJobConfig.model_validate({"environment_build_timeout_multiplier": 2.0})


def test_exec_job_config_rejects_extra_instruction_paths():
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ExecJobConfig.model_validate(
            {"extra_instruction_paths": ["prompts/context.md"]}
        )


def test_exec_job_config_rejects_extra_instructions():
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ExecJobConfig.model_validate(
            {"extra_instructions": ["Do not use multimodal tools."]}
        )


def test_exec_job_config_reuses_job_concurrency_validation():
    with pytest.raises(ValidationError, match="cannot exceed n_concurrent_trials"):
        ExecJobConfig.model_validate(
            {
                "n_concurrent_trials": 2,
                "agents": [{"name": "claude-code", "n_concurrent": 3}],
            }
        )


def test_exec_reduce_environment_does_not_expose_paths_or_path():
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ExecReduceEnvironment.model_validate({"paths": ["map-artifacts"]})

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ExecReduceEnvironment.model_validate({"path": "environments/reduce"})


def test_exec_config_rejects_workflow_name_and_output_dir():
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ExecConfig.model_validate(
            {
                "name": "label-summarization",
                "map": {
                    "compile": {
                        "instructions": [{"text": "Write an answer."}],
                    }
                },
            }
        )

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ExecConfig.model_validate(
            {
                "output_dir": "exec/label-summarization",
                "map": {
                    "compile": {
                        "instructions": [{"text": "Write an answer."}],
                    }
                },
            }
        )


def test_exec_config_accepts_map_compile_and_reduce_task():
    config = ExecConfig.model_validate(
        {
            "schema_version": "1.0",
            "map": {
                "compile": {
                    "task_name_prefix": "label",
                    "output_dir": "exec/label-summarization/tasks",
                    "artifacts": [
                        "/app/result.json",
                        {
                            "source": "/app/report.json",
                            "destination": "report.json",
                        },
                    ],
                    "instructions": [{"path": "prompts/label.md"}],
                    "environments": [
                        {
                            "docker_image": "python:3.12",
                            "workdir": "/app",
                            "paths": ["inputs/*.json"],
                        }
                    ],
                    "verifiers": [
                        {"auto_verifier": {"required_artifacts": ["/app/result.json"]}}
                    ],
                },
                "job": {
                    "jobs_dir": "exec/label-summarization/jobs",
                    "n_attempts": 1,
                    "n_concurrent_trials": 16,
                    "agents": [
                        {
                            "name": "claude-code",
                            "model_name": "claude-sonnet-4-6",
                        }
                    ],
                    "environment": {"type": "docker"},
                },
            },
            "reduce": {
                "task": {
                    "task_name": "reduce",
                    "output_dir": "exec/label-summarization/tasks",
                    "instruction": {"path": "prompts/reduce.md"},
                    "artifacts": ["/app/summary.json"],
                    "environment": {
                        "docker_image": "python:3.12",
                        "workdir": "/app",
                    },
                    "verifier": {
                        "auto_verifier": {"required_artifacts": ["/app/summary.json"]}
                    },
                },
                "job": {
                    "jobs_dir": "exec/label-summarization/jobs",
                    "agents": [
                        {
                            "name": "claude-code",
                            "model_name": "claude-sonnet-4-6",
                        }
                    ],
                    "environment": {"type": "docker"},
                },
            },
        }
    )

    assert config.map == ExecMapConfig(
        compile=CompileConfig(
            task_name_prefix="label",
            output_dir=Path("exec/label-summarization/tasks"),
            artifacts=[
                "/app/result.json",
                ArtifactConfig(source="/app/report.json", destination="report.json"),
            ],
            instructions=[CompileInstruction(path=Path("prompts/label.md"))],
            environments=[
                CompileEnvironment(
                    docker_image="python:3.12",
                    workdir="/app",
                    paths=["inputs/*.json"],
                )
            ],
            verifiers=[
                CompileVerifier(
                    auto_verifier=CompileAutoVerifierConfig(
                        required_artifacts=["/app/result.json"]
                    )
                )
            ],
        ),
        job=ExecJobConfig(
            jobs_dir=Path("exec/label-summarization/jobs"),
            n_attempts=1,
            n_concurrent_trials=16,
            agents=[
                AgentConfig(
                    name="claude-code",
                    model_name="claude-sonnet-4-6",
                )
            ],
            environment=EnvironmentConfig(type="docker"),
        ),
    )
    assert config.reduce == ExecReduceConfig(
        task=ExecReduceTaskConfig(
            task_name="reduce",
            output_dir=Path("exec/label-summarization/tasks"),
            instruction=CompileInstruction(path=Path("prompts/reduce.md")),
            artifacts=["/app/summary.json"],
            environment=ExecReduceEnvironment(
                docker_image="python:3.12",
                workdir="/app",
            ),
            verifier=CompileVerifier(
                auto_verifier=CompileAutoVerifierConfig(
                    required_artifacts=["/app/summary.json"]
                )
            ),
        ),
        job=ExecJobConfig(
            jobs_dir=Path("exec/label-summarization/jobs"),
            agents=[
                AgentConfig(
                    name="claude-code",
                    model_name="claude-sonnet-4-6",
                )
            ],
            environment=EnvironmentConfig(type="docker"),
        ),
    )


def test_exec_config_reduce_requires_map_artifacts():
    with pytest.raises(ValidationError, match="reduce requires map.compile.artifacts"):
        ExecConfig.model_validate(
            {
                "map": {
                    "compile": {
                        "instructions": [{"text": "Write an answer."}],
                    }
                },
                "reduce": {
                    "task": {
                        "output_dir": "tasks",
                        "instruction": {"text": "Summarize the map artifacts."},
                    }
                },
            }
        )


def test_exec_config_yaml_round_trips():
    config = ExecConfig.model_validate_yaml(
        """
schema_version: "1.0"

map:
  compile:
    task_name_prefix: label
    output_dir: exec/label-summarization/tasks
    artifacts:
      - /app/result.json
    instructions:
      - path: prompts/label.md
    environments:
      - docker_image: python:3.12
        workdir: /app
        paths:
          - inputs/*.json
    verifiers:
      - auto_verifier:
          required_artifacts:
            - /app/result.json

  job:
    jobs_dir: exec/label-summarization/jobs
    n_attempts: 1
    n_concurrent_trials: 16
    agents:
      - name: claude-code
        model_name: claude-sonnet-4-6
    environment:
      type: docker

reduce:
  task:
    task_name: reduce
    output_dir: exec/label-summarization/tasks
    instruction:
      path: prompts/reduce.md
    artifacts:
      - /app/summary.json
    environment:
      docker_image: python:3.12
      workdir: /app
    verifier:
      auto_verifier:
        required_artifacts:
          - /app/summary.json
  job:
    jobs_dir: exec/label-summarization/jobs
    agents:
      - name: claude-code
        model_name: claude-sonnet-4-6
"""
    )

    dumped = config.model_dump_yaml()
    round_tripped = ExecConfig.model_validate_yaml(dumped)

    assert round_tripped == config


@pytest.mark.parametrize(
    "name",
    [
        "",
        "  ",
        ".",
        "..",
        "nested/name",
        "nested\\name",
        "/absolute",
        "C:\\absolute",
        "C:relative",
        "bad\x00name",
        "bad\x1fname",
        "bad\x7fname",
        "bad\x9fname",
    ],
)
def test_exec_config_rejects_unsafe_names(name):
    with pytest.raises(ValidationError, match="job_name"):
        ExecJobConfig(job_name=name)
    with pytest.raises(ValidationError, match="task_name"):
        ExecReduceTaskConfig(
            task_name=name,
            output_dir=Path("tasks"),
            instruction=CompileInstruction(text="Summarize."),
        )
    for field in ("task_name_prefix", "dataset_name"):
        compile_data = {field: name}
        with pytest.raises(ValidationError, match=field):
            ExecConfig.model_validate({"map": {"compile": compile_data}})
        with pytest.raises(ValidationError, match=field):
            ExecMapConfig(compile=CompileConfig.model_validate(compile_data))


@pytest.mark.parametrize("value", ["", "  ", "bad\x00", "bad\x7f", "bad\x85"])
def test_exec_job_and_reduce_reject_invalid_paths(value):
    with pytest.raises(ValidationError, match="jobs_dir"):
        ExecJobConfig.model_validate({"jobs_dir": value})
    if value:
        with pytest.raises(ValidationError, match="jobs_dir"):
            ExecJobConfig(jobs_dir=Path(value))
    for field in ("output_dir", "task_template"):
        data = {
            "output_dir": "tasks",
            "instruction": {"text": "Summarize."},
            field: value,
        }
        with pytest.raises(ValidationError, match=field):
            ExecReduceTaskConfig.model_validate(data)
        if value:
            data[field] = Path(value)
            with pytest.raises(ValidationError, match=field):
                ExecReduceTaskConfig.model_validate(data)


@pytest.mark.parametrize("value", ["", "  ", "bad\x00", "bad\x7f", "bad\x85"])
def test_exec_rejects_invalid_schema_version(value):
    with pytest.raises(ValidationError, match="schema_version"):
        ExecConfig.model_validate({"schema_version": value, "map": {"compile": {}}})


@pytest.mark.parametrize(
    "field, compile_data",
    [
        ("path", {"instructions": (item for item in [{"path": ""}])}),
        (
            "environment.paths",
            {"environments": iter([{"paths": iter(["bad\x00"])}])},
        ),
        (
            "artifact.exclude",
            {"artifacts": iter([{"source": "/app/result", "exclude": iter(["  "])}])},
        ),
        (
            "required_artifacts",
            {
                "verifiers": iter(
                    [{"auto_verifier": {"required_artifacts": iter(["bad\x7f"])}}]
                )
            },
        ),
        (
            "artifact_json_schemas path",
            {
                "verifiers": iter(
                    [{"auto_verifier": {"artifact_json_schemas": {"/app/result": ""}}}]
                )
            },
        ),
    ],
)
def test_exec_map_rejects_invalid_generator_values(field, compile_data):
    with pytest.raises(ValidationError, match=field):
        ExecConfig.model_validate({"map": {"compile": compile_data}})


def test_exec_reduce_rejects_invalid_generator_values():
    with pytest.raises(ValidationError, match="required_artifacts"):
        ExecReduceTaskConfig.model_validate(
            {
                "output_dir": "tasks",
                "instruction": {"text": "Summarize."},
                "verifier": {"auto_verifier": {"required_artifacts": iter(["  "])}},
            }
        )


def test_exec_config_preserves_valid_generator_values():
    config = ExecConfig.model_validate(
        {
            "map": {
                "compile": {
                    "instructions": iter([{"path": "prompts/map.md"}]),
                    "environments": [{"paths": iter(["inputs/*.json"])}],
                    "artifacts": [
                        {"source": "/app/results", "exclude": iter(["*.tmp"])}
                    ],
                    "verifiers": iter(
                        [
                            {
                                "auto_verifier": {
                                    "required_artifacts": iter(["/app/results"])
                                }
                            }
                        ]
                    ),
                }
            },
            "reduce": {
                "task": {
                    "output_dir": "tasks",
                    "instruction": {"text": "Summarize."},
                    "artifacts": iter(["/app/summary"]),
                    "verifier": {
                        "auto_verifier": {"required_artifacts": iter(["/app/summary"])}
                    },
                }
            },
        }
    )
    assert config.map.compile.instructions == [
        CompileInstruction(path=Path("prompts/map.md"))
    ]
    assert config.map.compile.environments[0].paths == ["inputs/*.json"]
    assert config.map.compile.artifacts == [
        ArtifactConfig(source="/app/results", exclude=["*.tmp"])
    ]
    assert config.map.compile.verifiers == [
        CompileVerifier(
            auto_verifier=CompileAutoVerifierConfig(required_artifacts=["/app/results"])
        )
    ]
    assert config.reduce is not None
    assert config.reduce.task.artifacts == ["/app/summary"]
    assert config.reduce.task.verifier == CompileVerifier(
        auto_verifier=CompileAutoVerifierConfig(required_artifacts=["/app/summary"])
    )


@pytest.mark.parametrize(
    "field, compile_data",
    [
        ("schema_version", lambda value: {"schema_version": value}),
        ("output_dir", lambda value: {"output_dir": value}),
        ("task_template", lambda value: {"task_template": value}),
        ("instruction.text", lambda value: {"instructions": [value]}),
        ("text", lambda value: {"instructions": [{"text": value}]}),
        ("path", lambda value: {"instructions": [{"path": value}]}),
        ("path", lambda value: {"environments": [{"path": value}]}),
        ("environment.paths", lambda value: {"environments": [{"paths": [value]}]}),
        ("workdir", lambda value: {"environments": [{"workdir": value}]}),
        ("docker_image", lambda value: {"environments": [{"docker_image": value}]}),
        ("path", lambda value: {"verifiers": [{"path": value}]}),
        ("artifact", lambda value: {"artifacts": [value]}),
        ("source", lambda value: {"artifacts": [{"source": value}]}),
        (
            "destination",
            lambda value: {
                "artifacts": [{"source": "/app/result", "destination": value}]
            },
        ),
        (
            "artifact.exclude",
            lambda value: {
                "artifacts": [{"source": "/app/result", "exclude": [value]}]
            },
        ),
        (
            "required_artifacts",
            lambda value: {
                "verifiers": [{"auto_verifier": {"required_artifacts": [value]}}]
            },
        ),
        (
            "reward_artifact",
            lambda value: {
                "verifiers": [{"auto_verifier": {"reward_artifact": value}}]
            },
        ),
        (
            "artifact_json_schemas key",
            lambda value: {
                "verifiers": [
                    {"auto_verifier": {"artifact_json_schemas": {value: "schema.json"}}}
                ]
            },
        ),
        (
            "artifact_json_schemas path",
            lambda value: {
                "verifiers": [
                    {"auto_verifier": {"artifact_json_schemas": {"/app/result": value}}}
                ]
            },
        ),
    ],
)
def test_exec_map_rejects_invalid_compile_fields(field, compile_data):
    for value in ("", "   ", "bad\x00value", "bad\x7fvalue", "bad\x85value"):
        with pytest.raises(ValidationError, match=field):
            ExecConfig.model_validate({"map": {"compile": compile_data(value)}})

    compile_config = CompileConfig.model_validate(compile_data("bad\x9fvalue"))
    with pytest.raises(ValidationError, match=field.rsplit(".", 1)[-1]):
        ExecMapConfig(compile=compile_config)


@pytest.mark.parametrize(
    "field, value",
    [
        ("instruction", {"path": ""}),
        ("instruction", {"text": "  "}),
        ("verifier", {"path": ""}),
        ("artifacts", ["  "]),
        ("environment", {"workdir": "  "}),
        ("environment", {"docker_image": "bad\x00image"}),
        ("instruction", CompileInstruction(text="bad\x7ftext")),
        ("instruction", CompileInstruction(path=Path("bad\x1fpath"))),
        ("verifier", CompileVerifier(path=Path("bad\x85path"))),
        (
            "verifier",
            CompileVerifier(
                auto_verifier=CompileAutoVerifierConfig(reward_artifact="bad\x9fpath")
            ),
        ),
        ("artifacts", [ArtifactConfig(source="bad\x00path")]),
        ("environment", ExecReduceEnvironment(workdir="bad\x7fpath")),
    ],
)
def test_exec_reduce_rejects_invalid_nested_fields(field, value):
    with pytest.raises(ValidationError, match="must not be blank or contain control"):
        ExecReduceTaskConfig.model_validate(
            {
                "output_dir": Path("tasks"),
                "instruction": CompileInstruction(text="Summarize."),
                field: value,
            }
        )


def test_exec_config_accepts_absolute_and_glob_paths_and_default_values():
    config = ExecConfig.model_validate(
        {
            "map": {
                "compile": {
                    "task_name_prefix": "my tasks",
                    "output_dir": "/tmp/tasks",
                    "task_template": ".",
                    "instructions": ["Write an answer."],
                    "artifacts": [{"source": "/app/results", "exclude": ["*.tmp"]}],
                    "environments": [{"paths": ["/tmp/inputs/**/*.json"]}],
                },
                "job": {"jobs_dir": "/tmp/jobs"},
            },
        }
    )
    assert config.map.compile.output_dir == Path("/tmp/tasks")
    assert config.map.compile.task_template == Path(".")
    assert config.map.compile.task_name_prefix == "my tasks"
    assert config.map.compile.instructions == [
        CompileInstruction(text="Write an answer.")
    ]
    assert config.map.compile.environments[0].paths == ["/tmp/inputs/**/*.json"]
    assert config.map.job.jobs_dir == Path("/tmp/jobs")
    assert config.map.job.job_name is None
    assert config.reduce is None
    assert ExecConfig(map=ExecMapConfig(compile=CompileConfig())).map.compile == (
        CompileConfig()
    )
