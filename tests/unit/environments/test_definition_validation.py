import traceback

import pytest

from harbor.environments.definition import (
    require_agent_environment_definition,
    validate_environment_import_path,
    validate_environment_name,
    validate_environment_resources,
)

SECRET_VALUE = "secret-input-value"


def test_missing_definition_error_does_not_echo_directory(tmp_path):
    with pytest.raises(FileNotFoundError, match="Dockerfile") as exc:
        require_agent_environment_definition(tmp_path / SECRET_VALUE)
    assert SECRET_VALUE not in "".join(traceback.format_exception(exc.value))


@pytest.mark.parametrize("name", ["task", "task-name:run-1", " task "])
def test_valid_environment_name(name):
    validate_environment_name(name)


@pytest.mark.parametrize("name", [None, "", " \t\n", 123, [SECRET_VALUE]])
def test_invalid_environment_name(name):
    with pytest.raises(
        ValueError, match="environment_name must be a nonblank string"
    ) as exc:
        validate_environment_name(name)
    assert SECRET_VALUE not in "".join(traceback.format_exception(exc.value))


@pytest.mark.parametrize("path", ["plugin:Environment", "plugin._impl:MyEnvironment"])
def test_valid_import_path(path):
    validate_environment_import_path(path)


@pytest.mark.parametrize(
    "path",
    [
        None,
        "",
        "  \t",
        "plugin.Environment",
        ":Environment",
        "plugin:",
        ".plugin:Environment",
        "plugin..impl:Environment",
        "plugin:Outer.Environment",
        "plugin:Environment:other",
        "plugin: Environment",
        "plugin:2Environment",
        f"{SECRET_VALUE}:Environment",
    ],
)
def test_malformed_import_path(path):
    with pytest.raises(
        ValueError, match=r"import_path must be in format 'module\.path:ClassName'"
    ) as exc:
        validate_environment_import_path(path)
    assert SECRET_VALUE not in "".join(traceback.format_exception(exc.value))


def test_unspecified_resources():
    validate_environment_resources()


@pytest.mark.parametrize("cpus", [1, 2.0, 0.5, 2.75])
@pytest.mark.parametrize("gpus", [-1, 0, 2])
def test_valid_resources(cpus, gpus):
    validate_environment_resources(cpus=cpus, memory_mb=256, storage_mb=1024, gpus=gpus)


@pytest.mark.parametrize(
    "cpus",
    [
        0,
        -1,
        -0.5,
        float("nan"),
        float("inf"),
        float("-inf"),
        True,
        SECRET_VALUE,
        pytest.param(10**400, id="float-overflow"),
    ],
)
def test_invalid_cpu(cpus):
    with pytest.raises(
        ValueError, match="cpus must be a positive finite number"
    ) as exc:
        validate_environment_resources(cpus=cpus)
    assert SECRET_VALUE not in "".join(traceback.format_exception(exc.value))


@pytest.mark.parametrize("field", ["memory_mb", "storage_mb"])
@pytest.mark.parametrize("value", [False, True, -1, 0, 1.5, 2.0, SECRET_VALUE])
def test_invalid_memory_and_storage(field, value):
    with pytest.raises(ValueError, match=f"{field} must be a positive integer") as exc:
        validate_environment_resources(**{field: value})
    assert SECRET_VALUE not in "".join(traceback.format_exception(exc.value))


@pytest.mark.parametrize("gpus", [-2, True, False, 1.5, 2.0, SECRET_VALUE])
def test_invalid_gpu_count(gpus):
    with pytest.raises(
        ValueError, match="gpus must be an integer greater than or equal to -1"
    ) as exc:
        validate_environment_resources(gpus=gpus)
    assert SECRET_VALUE not in "".join(traceback.format_exception(exc.value))
