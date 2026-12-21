from pathlib import Path
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from harbor.cli import adapter_review, adapter_wizard
from harbor.cli.adapters import adapters_app

runner = CliRunner()
pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "adapter_id",
    ["", " ", ".", "..", "/", "a/b", "a\\b", "valid\n", "valid\x00", "valid\x7f"],
)
def test_init_rejects_invalid_adapter_id_before_wizard(monkeypatch, adapter_id):
    wizard = Mock()
    monkeypatch.setattr(adapter_wizard, "AdapterWizard", wizard)

    result = runner.invoke(adapters_app, ["init", "--", adapter_id])

    assert result.exit_code == 1
    assert "adapter ID" in result.output
    wizard.assert_not_called()


@pytest.mark.parametrize("adapter_id", [None, "my-adapter-2"])
def test_init_accepts_valid_adapter_id(monkeypatch, adapter_id):
    wizard = Mock()
    monkeypatch.setattr(adapter_wizard, "AdapterWizard", wizard)

    args = ["init"] if adapter_id is None else ["init", adapter_id]
    result = runner.invoke(adapters_app, args)

    assert result.exit_code == 0
    assert wizard.call_args.kwargs["adapter_id"] == adapter_id
    wizard.return_value.run.assert_called_once_with()


@pytest.fixture
def review_stubs(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "adapter-dir").mkdir()
    (tmp_path / "regular-file").touch()
    structural = Mock(return_value=(True, "Structural findings"))
    ai = Mock(return_value="AI findings")
    monkeypatch.setattr(adapter_review, "run_structural_validation", structural)
    monkeypatch.setattr(adapter_review, "run_ai_review", ai)
    return structural, ai


@pytest.mark.parametrize("agent", ["", "other", "claude\n"])
@pytest.mark.parametrize("skip_ai", [True, False])
def test_review_rejects_unsupported_agent(review_stubs, agent, skip_ai):
    args = ["review", "--path", "adapter-dir", "--agent", agent]
    if skip_ai:
        args.append("--skip-ai")
    result = runner.invoke(adapters_app, args)

    assert result.exit_code == 1
    assert "review agent" in result.output
    structural, ai = review_stubs
    structural.assert_not_called()
    ai.assert_not_called()


@pytest.mark.parametrize("option", ["--path", "--output", "--original-fork-repo"])
@pytest.mark.parametrize("value", ["", "   ", "a\x00b", "a\x1fb", "a\x7fb"])
def test_review_rejects_blank_and_control_paths(review_stubs, option, value):
    args = ["review", "--skip-ai", option, value]
    if option != "--path":
        args.extend(["--path", "adapter-dir"])
    result = runner.invoke(adapters_app, args)

    assert result.exit_code == 1
    assert "path must not be blank or contain control characters" in result.output
    structural, ai = review_stubs
    structural.assert_not_called()
    ai.assert_not_called()


@pytest.mark.parametrize(
    "option,value",
    [
        ("--path", "missing"),
        ("--path", "regular-file"),
        ("--output", "adapter-dir"),
        ("--output", "regular-file/nested/report.md"),
        ("--original-fork-repo", "missing"),
        ("--original-fork-repo", "regular-file"),
    ],
)
def test_review_rejects_invalid_path_before_work(review_stubs, option, value):
    args = ["review", "--skip-ai", option, value]
    if option != "--path":
        args.extend(["--path", "adapter-dir"])
    result = runner.invoke(adapters_app, args)

    assert result.exit_code == 1
    assert "Error:" in result.output
    structural, ai = review_stubs
    structural.assert_not_called()
    ai.assert_not_called()


@pytest.mark.parametrize("path", ["../adapter-dir", "outside-link"])
def test_review_does_not_follow_fallback_outside_adapters(review_stubs, path):
    Path("adapters").mkdir()
    Path("adapters/outside-link").symlink_to(Path("adapter-dir").resolve())

    result = runner.invoke(adapters_app, ["review", "--path", path, "--skip-ai"])

    assert result.exit_code == 1
    assert "Error:" in result.output
    structural, ai = review_stubs
    structural.assert_not_called()
    ai.assert_not_called()


@pytest.mark.parametrize("path", ["adapter-dir", "explicit", "absolute", "."])
@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_review_accepts_explicit_and_fallback_paths(
    review_stubs, tmp_path, path, agent
):
    Path("adapters/explicit").mkdir(parents=True)
    if path == "absolute":
        path = str(tmp_path / "adapter-dir")
    expected_path = Path("adapters/explicit") if path == "explicit" else Path(path)
    result = runner.invoke(
        adapters_app, ["review", "--path", path, "--agent", agent, "--skip-ai"]
    )

    assert result.exit_code == 0
    structural, ai = review_stubs
    structural.assert_called_once_with(expected_path)
    ai.assert_not_called()
    assert "Structural findings" in Path("adapter-review-report.md").read_text()


def test_review_keeps_explicit_fork_and_output_paths(
    review_stubs, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path / "adapter-dir")
    fork_dir = Path("../fork")
    fork_dir.mkdir()
    output = Path("../reports/new/report.md")
    result = runner.invoke(
        adapters_app,
        [
            "review",
            "--path",
            ".",
            "--agent",
            "codex",
            "--original-fork-repo",
            str(fork_dir),
            "--output",
            str(output),
        ],
    )

    assert result.exit_code == 0
    structural, ai = review_stubs
    structural.assert_called_once_with(Path("."))
    ai.assert_called_once_with(Path("."), agent="codex", model=None, fork_dir=fork_dir)
    report = output.read_text()
    assert "Structural findings" in report
    assert "AI findings" in report


def test_review_handles_report_write_failure(review_stubs):
    structural, ai = review_stubs
    report = Path("report.md")

    def fail_write(_):
        report.mkdir()
        return True, "Structural findings"

    structural.side_effect = fail_write
    result = runner.invoke(
        adapters_app,
        ["review", "--path", "adapter-dir", "--output", str(report), "--skip-ai"],
    )

    assert result.exit_code == 1
    assert "unable to save review" in result.output
    ai.assert_not_called()
