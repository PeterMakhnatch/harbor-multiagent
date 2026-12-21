from __future__ import annotations

from pathlib import Path

import pytest

import harbor.cli.adapter_wizard as adapter_wizard_module
from harbor.cli.adapter_wizard import AdapterWizard


@pytest.fixture(autouse=True)
def isolated_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


@pytest.fixture(autouse=True)
def uv_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[str], Path, bool]]:
    calls: list[tuple[list[str], Path, bool]] = []

    def fake_run(command: list[str], cwd: Path, check: bool) -> None:
        calls.append((command, Path(cwd), check))
        adapter_id = command[2]
        root = Path(cwd).resolve()
        target = root / adapter_id
        if target.resolve(strict=False).parent != root:
            raise RuntimeError("Refusing unsafe test path")
        package = target / "src" / adapter_id.replace("-", "_")
        package.mkdir(parents=True)
        (target / "pyproject.toml").write_text(f'name = "{adapter_id}"\n')

    monkeypatch.setattr(adapter_wizard_module.subprocess, "run", fake_run)
    return calls


@pytest.mark.parametrize("name", ["", "   \t", "Bad\nName", "Bad\x1b[31m", "x" * 201])
def test_noninteractive_rejects_invalid_benchmark_names(
    tmp_path: Path, name: str, uv_calls: list[tuple[list[str], Path, bool]]
) -> None:
    wizard = AdapterWizard(tmp_path / "adapters", name=name, adapter_id="valid-id")

    with pytest.raises(ValueError, match="Benchmark name"):
        wizard.run()

    assert uv_calls == []


@pytest.mark.parametrize(
    "adapter_id",
    [
        "../escape",
        "/tmp/escape",
        "UPPER",
        "bad_underscore",
        "bad id",
        "valid\n",
        "-leading",
        "trailing-",
        "a" * 65,
    ],
)
def test_noninteractive_rejects_invalid_adapter_ids(
    tmp_path: Path, adapter_id: str, uv_calls: list[tuple[list[str], Path, bool]]
) -> None:
    wizard = AdapterWizard(
        tmp_path / "adapters", name="Valid Bench", adapter_id=adapter_id
    )

    with pytest.raises(ValueError, match="Adapter ID"):
        wizard.run()

    assert uv_calls == []


@pytest.mark.parametrize("adapter_id", ["a", "valid-id", "a" * 64])
def test_noninteractive_preserves_valid_adapter_ids(
    tmp_path: Path, adapter_id: str, uv_calls: list[tuple[list[str], Path, bool]]
) -> None:
    adapters_dir = tmp_path / "adapters"

    AdapterWizard(adapters_dir, name="Valid Bench", adapter_id=adapter_id).run()

    assert (adapters_dir / adapter_id / "README.md").is_file()
    assert uv_calls[0][0] == [
        "uv",
        "init",
        adapter_id,
        "--no-workspace",
        "--package",
    ]


def test_symlink_target_is_rejected_without_deleting_its_destination(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    uv_calls: list[tuple[list[str], Path, bool]],
) -> None:
    adapters_dir = tmp_path / "adapters"
    adapters_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "keep.txt"
    marker.write_text("keep")
    (adapters_dir / "linked").symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr("builtins.input", lambda prompt: "y")

    wizard = AdapterWizard(adapters_dir, name="Valid Bench", adapter_id="linked")
    with pytest.raises(SystemExit):
        wizard.run()

    assert marker.read_text() == "keep"
    assert uv_calls == []


def test_interactive_input_length_is_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wizard = AdapterWizard(tmp_path / "adapters")
    monkeypatch.setattr("builtins.input", lambda prompt: "x" * 4097)

    with pytest.raises(ValueError, match="at most 4096 characters"):
        wizard._input_with_color("Value: ", "")


def test_oversized_wizard_config_has_a_clear_diagnostic(
    tmp_path: Path, isolated_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = isolated_home / ".cache/harbor/wizard.json"
    config.parent.mkdir(parents=True)
    config.write_bytes(b" " * (64 * 1024 + 1))

    AdapterWizard(tmp_path / "adapters")

    captured = capsys.readouterr()
    assert "Could not load wizard config" in captured.out
    assert "65536-byte limit" in captured.out


@pytest.mark.parametrize(
    ("template_name", "contents", "diagnostic"),
    [
        ("README.md", "x" * (1024 * 1024 + 1), "1048576-byte limit"),
        (
            "task-template/instruction.md",
            "x" * (1024 * 1024 + 1),
            "1048576-byte limit",
        ),
        ("README.md", "{%", "Could not create adapter"),
    ],
)
def test_bad_templates_have_clear_diagnostics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    template_name: str,
    contents: str,
    diagnostic: str,
) -> None:
    fake_cli = tmp_path / "cli"
    template_dir = fake_cli / "template-adapter"
    template_file = template_dir / template_name
    template_file.parent.mkdir(parents=True, exist_ok=True)
    template_file.write_text(contents)
    monkeypatch.setattr(
        adapter_wizard_module, "__file__", str(fake_cli / "adapter_wizard.py")
    )
    wizard = AdapterWizard(
        tmp_path / "adapters", name="Valid Bench", adapter_id="valid-id"
    )

    with pytest.raises(SystemExit):
        wizard.run()

    assert diagnostic in capsys.readouterr().out


def test_terminal_output_removes_untrusted_control_sequences(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wizard = AdapterWizard(tmp_path / "adapters")

    wizard._print_with_color("name\x1b[31m\x9b2J\r\a", color="")

    output = capsys.readouterr().out
    assert "\x1b[31m" not in output
    assert "\x9b" not in output
    assert "\r" not in output
    assert "\a" not in output
    assert "name[31m2J" in output
