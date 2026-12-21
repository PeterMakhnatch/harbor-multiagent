import json
import os
import runpy
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from harbor.agents.installed import nemo_agent_run_wrapper as wrapper


def _install_nat(monkeypatch: pytest.MonkeyPatch, steps=None):
    steps = [] if steps is None else steps
    module_names = [
        "nat",
        "nat.utils",
        "nat.utils.io",
        "nat.utils.io.yaml_tools",
        "nat.utils.atif_converter",
        "nat.data_models",
        "nat.data_models.config",
        "nat.runtime",
        "nat.runtime.loader",
        "nat.runtime.session",
        "nat.builder",
        "nat.builder.workflow_builder",
        "nat.builder.runtime_event_subscriber",
        "nat.plugins",
        "nat.plugins.eval",
        "nat.plugins.eval.utils",
        "nat.plugins.eval.utils.intermediate_step_adapter",
    ]
    modules = {name: MagicMock() for name in module_names}
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)

    modules["nat.utils.io.yaml_tools"].yaml_load.return_value = {}
    runner = MagicMock()
    runner.result = AsyncMock(return_value="done")
    session = MagicMock()
    session.run.return_value.__aenter__.return_value = runner
    manager = MagicMock()
    manager.shutdown = AsyncMock()
    manager.session.return_value.__aenter__.return_value = session
    modules["nat.runtime.session"].SessionManager.create = AsyncMock(
        return_value=manager
    )
    modules["nat.builder.runtime_event_subscriber"].pull_intermediate = AsyncMock(
        return_value=steps
    )
    adapter = modules[
        "nat.plugins.eval.utils.intermediate_step_adapter"
    ].IntermediateStepAdapter.return_value
    adapter.validate_intermediate_steps.side_effect = lambda value: value
    converter = modules[
        "nat.utils.atif_converter"
    ].IntermediateStepToATIFConverter.return_value
    converter.convert.return_value.to_json_dict.return_value = {"steps": steps}
    return SimpleNamespace(modules=modules, session=session)


def _run_cli(monkeypatch: pytest.MonkeyPatch, arguments: list[str]):
    monkeypatch.setattr(sys, "argv", [wrapper.__file__, *arguments])
    runpy.run_path(wrapper.__file__, run_name="__main__")


def test_cli_preserves_multiline_and_writes_private_atomic_trajectory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.chdir(tmp_path)
    nat = _install_nat(monkeypatch, steps=[{"step": 1}])
    output = tmp_path / "trajectory.json"
    instruction = "first line\nsecond line\twith a tab\n\nlast line"

    _run_cli(
        monkeypatch,
        [
            "missing-workflow.yml",
            instruction,
            "--trajectory-output",
            str(output),
        ],
    )

    nat.session.run.assert_called_once_with(instruction)
    assert json.loads(output.read_text()) == {"steps": [{"step": 1}]}
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert not list(tmp_path.glob(".nemo-trajectory-*"))


def test_cli_treats_option_like_second_argument_as_literal_instruction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.chdir(tmp_path)
    nat = _install_nat(monkeypatch)

    _run_cli(monkeypatch, ["workflow.yml", "--trajectory-output"])

    nat.session.run.assert_called_once_with("--trajectory-output")


@pytest.mark.parametrize(
    "instruction",
    ["", " \n\t", "bad\x00value", "bad\x1bvalue", "bad\x7fvalue", "bad\x85value"],
)
async def test_invalid_instructions_are_rejected_without_echoing_input(
    instruction: str,
):
    with pytest.raises(
        ValueError, match="must not be blank|control characters"
    ) as error:
        await wrapper.main("workflow.yml", instruction)

    assert "bad" not in str(error.value)


async def test_paths_reject_directories_traversal_and_missing_parents(tmp_path: Path):
    with pytest.raises(ValueError, match="regular file when it exists"):
        await wrapper.main(str(tmp_path), "valid instruction")
    with pytest.raises(ValueError, match="Configuration path.*parent traversal"):
        await wrapper.main(str(tmp_path / ".." / "config.yml"), "valid instruction")
    with pytest.raises(ValueError, match="Trajectory path.*parent traversal"):
        await wrapper.main(
            "workflow.yml",
            "valid instruction",
            str(tmp_path / ".." / "trajectory.json"),
        )
    with pytest.raises(ValueError, match="parent directory must exist"):
        await wrapper.main(
            "workflow.yml",
            "valid instruction",
            str(tmp_path / "missing" / "trajectory.json"),
        )


async def test_trajectory_rejects_symlink_without_changing_target(tmp_path: Path):
    target = tmp_path / "target.json"
    target.write_text("original")
    output = tmp_path / "trajectory.json"
    output.symlink_to(target)

    with pytest.raises(ValueError, match="not a symlink"):
        await wrapper.main("workflow.yml", "valid instruction", str(output))

    assert target.read_text() == "original"


async def test_failed_trajectory_write_preserves_output_and_hides_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    monkeypatch.chdir(tmp_path)
    _install_nat(monkeypatch)
    output = tmp_path / "trajectory.json"
    output.write_text("original")
    monkeypatch.setattr(
        wrapper.json,
        "dump",
        MagicMock(side_effect=TypeError("credential-value")),
    )

    await wrapper.main("workflow.yml", "valid instruction", str(output))

    captured = capsys.readouterr()
    assert output.read_text() == "original"
    assert not list(tmp_path.glob(".nemo-trajectory-*"))
    assert "Failed to write trajectory" in captured.err
    assert "credential-value" not in captured.err
    assert "Traceback" not in captured.err


async def test_atomic_replace_does_not_overwrite_hardlink_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.chdir(tmp_path)
    _install_nat(monkeypatch, steps=[{"step": 1}])
    target = tmp_path / "target.json"
    target.write_text("original")
    output = tmp_path / "trajectory.json"
    os.link(target, output)

    await wrapper.main("workflow.yml", "valid instruction", str(output))

    assert json.loads(output.read_text()) == {"steps": [{"step": 1}]}
    assert target.read_text() == "original"
    assert output.stat().st_ino != target.stat().st_ino


@pytest.mark.parametrize(
    ("nvidia_level", "nat_level", "expected_level", "expected_nat"),
    [
        ("ERROR", "DEBUG", 40, "DEBUG"),
        ("INFO\nunsafe", "DEBUG\nunsafe", 30, "WARNING"),
    ],
)
async def test_main_sanitizes_logging_without_changing_valid_precedence(
    nvidia_level: str,
    nat_level: str,
    expected_level: int,
    expected_nat: str,
    monkeypatch: pytest.MonkeyPatch,
):
    _install_nat(monkeypatch)
    monkeypatch.setenv("NVIDIA_NAT_LOG_LEVEL", nvidia_level)
    monkeypatch.setenv("NAT_LOG_LEVEL", nat_level)
    basic_config = MagicMock()
    monkeypatch.setattr(wrapper.logging, "basicConfig", basic_config)

    await wrapper.main("workflow.yml", "valid instruction")

    basic_config.assert_called_once_with(level=expected_level)
    assert os.environ["NAT_LOG_LEVEL"] == expected_nat


def test_duplicate_real_trajectory_options_are_rejected(
    monkeypatch: pytest.MonkeyPatch, capsys
):
    with pytest.raises(SystemExit) as exit_info:
        _run_cli(
            monkeypatch,
            [
                "config.yml",
                "instruction",
                "--trajectory-output",
                "first.json",
                "--trajectory-output",
                "second.json",
            ],
        )

    assert exit_info.value.code == 1
    assert "may only be provided once" in capsys.readouterr().err


def test_cli_validation_error_is_specific_but_does_not_echo_input(
    monkeypatch: pytest.MonkeyPatch, capsys
):
    with pytest.raises(SystemExit) as exit_info:
        _run_cli(monkeypatch, ["workflow.yml", "credential\x00value"])

    captured = capsys.readouterr()
    assert exit_info.value.code == 1
    assert "control characters" in captured.err
    assert "credential" not in captured.err
    assert "Traceback" not in captured.err


def test_cli_workflow_error_reports_only_operation_and_exception_class(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    monkeypatch.chdir(tmp_path)
    nat = _install_nat(monkeypatch)
    nat.modules["nat.data_models.config"].Config.side_effect = ValueError(
        "credential-bearing config input"
    )

    with pytest.raises(SystemExit) as exit_info:
        _run_cli(monkeypatch, ["workflow.yml", "valid instruction"])

    captured = capsys.readouterr()
    assert exit_info.value.code == 1
    assert "NAT workflow failed (ValueError)" in captured.err
    assert "credential-bearing" not in captured.err
    assert "Traceback" not in captured.err
