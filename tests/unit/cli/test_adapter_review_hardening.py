from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from harbor.cli import adapter_review


_METADATA = [
    {
        "adapter_name": "published-name",
        "adapter_builders": ["Harbor Team"],
        "original_benchmark": [],
        "harbor_adapter": [],
    }
]
_PARITY = [
    {
        "adapter_name": "published-name",
        "agent": "agent@1",
        "model": "model",
        "date": "2026-12-02",
        "adapter_pr": ["https://example.com/adapter"],
        "dataset_pr": ["https://example.com/dataset"],
        "parity_pr": ["https://example.com/parity"],
        "metrics": [
            {"benchmark_name": "benchmark", "metric": "score", "original": "1"}
        ],
    }
]


@pytest.fixture
def adapter(tmp_path: Path) -> Path:
    root = tmp_path / "adapter"
    template = root / "template"
    for directory in ("environment", "tests", "solution"):
        (template / directory).mkdir(parents=True, exist_ok=True)
    for relative in (
        "adapter.py",
        "run_adapter.py",
        "README.md",
        "template/instruction.md",
        "template/environment/Dockerfile",
        "template/tests/test.sh",
        "template/solution/solve.sh",
    ):
        (root / relative).write_text("")
    (root / "adapter_metadata.json").write_text(json.dumps(_METADATA))
    (root / "parity_experiment.json").write_text(json.dumps(_PARITY))
    (root / "pyproject.toml").write_text('[project]\nname = "adapter"\n')
    (template / "task.toml").write_text(
        '[task]\nname = "org/{task_id}"\nauthors = []\n'
        "[agent]\ntimeout_sec = {max_timeout}\n"
    )
    return root


def _reject_structural(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    validator = Mock()
    monkeypatch.setattr(adapter_review, "_find_validator_module", validator)
    with pytest.raises(ValueError):
        adapter_review.run_structural_validation(path)
    validator.assert_not_called()


def _assert_clean(text: str, secret: str) -> None:
    assert secret not in text
    assert "\x1b" not in text


@pytest.mark.parametrize("value", ["../adapter", "bad\x00name", "bad\x1bname"])
def test_structural_rejects_unsafe_roots_before_validator(
    adapter: Path, value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(adapter)
    _reject_structural(Path(value), monkeypatch)


def test_rejects_invalid_adapter_identifier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "invalid adapter"
    root.mkdir()
    _reject_structural(root, monkeypatch)


def test_structural_rejects_symlink_root(
    adapter: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    link = tmp_path / "linked"
    link.symlink_to(adapter, target_is_directory=True)
    _reject_structural(link, monkeypatch)


@pytest.mark.parametrize("relative", ["adapter_metadata.json", "template"])
def test_structural_rejects_symlink_entries(
    adapter: Path, relative: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = adapter / relative
    outside = tmp_path / "outside"
    source.rename(outside)
    source.symlink_to(outside, target_is_directory=source.name == "template")
    _reject_structural(adapter, monkeypatch)


@pytest.mark.parametrize("parent_link", [False, True])
def test_save_rejects_symlink_output(
    tmp_path: Path, parent_link: bool
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    output = tmp_path / "report.md"
    if parent_link:
        parent = tmp_path / "linked"
        parent.symlink_to(outside, target_is_directory=True)
        output = parent / "report.md"
    else:
        output.symlink_to(outside / "report.md")
    with pytest.raises(ValueError):
        adapter_review.save_review("adapter", "structural", "ai", output)
    assert not (outside / "report.md").exists()


@pytest.mark.parametrize("oversized", [False, True])
@pytest.mark.parametrize(
    "relative", ["adapter_metadata.json", "parity_experiment.json", "pyproject.toml"]
)
def test_structural_rejects_bad_known_files_before_validator(
    adapter: Path,
    relative: str,
    oversized: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = adapter / relative
    if oversized:
        original = path.read_text()
        if path.suffix == ".json":
            padding = " " * 1_100_000
        else:
            padding = "\n# " + "x" * 1_100_000
        path.write_text(original + padding)
    else:
        path.write_text("{broken" if path.suffix == ".json" else "[project")
    _reject_structural(adapter, monkeypatch)


def test_ai_rejects_invalid_file_without_backend_or_leaks(
    adapter: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    secret = "raw-secret"
    (adapter / "adapter_metadata.json").write_text(json.dumps({"wrong_shape": secret}))
    backend = Mock()
    monkeypatch.setattr(adapter_review, "_run_claude_review_async", backend)
    with pytest.raises(ValueError) as error:
        adapter_review.run_ai_review(adapter)
    backend.assert_not_called()
    captured = capsys.readouterr()
    _assert_clean(str(error.value) + captured.out + captured.err, secret)


@pytest.mark.parametrize("model", ["--not-a-model", "unsafe\x1b[31m"])
def test_invalid_model_is_not_dispatched_or_echoed(
    adapter: Path, model: str, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    backend = Mock()
    monkeypatch.setattr(adapter_review, "_run_claude_review_async", backend)
    with pytest.raises(ValueError) as error:
        adapter_review.run_ai_review(adapter, model=model)
    backend.assert_not_called()
    captured = capsys.readouterr()
    _assert_clean(str(error.value) + captured.out + captured.err, model)


def test_structural_report_omits_untrusted_findings(
    adapter: Path, capsys
) -> None:
    secret = "finding-secret"
    metadata = json.loads(json.dumps(_METADATA))
    metadata[0]["adapter_builders"] = [secret + "\x1b[31m"]
    (adapter / "adapter_metadata.json").write_text(json.dumps(metadata))
    _, report = adapter_review.run_structural_validation(adapter)
    captured = capsys.readouterr()
    _assert_clean(report + captured.out + captured.err, secret)


def test_validator_does_not_fall_back_to_cwd(
    adapter: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed = tmp_path / "installed" / "lib" / "harbor" / "cli"
    installed.mkdir(parents=True)
    monkeypatch.setattr(
        adapter_review, "__file__", str(installed / "adapter_review.py")
    )
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "validate_adapter.py").write_text("raise AssertionError('untrusted')")
    monkeypatch.chdir(tmp_path)
    passed, report = adapter_review.run_structural_validation(adapter)
    assert passed is True
    assert report == ""


def test_codex_stderr_does_not_leak(
    adapter: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    secret = "codex-stderr-secret"
    monkeypatch.setattr("shutil.which", lambda _: "/usr/bin/codex")
    process = SimpleNamespace(
        returncode=1, stdout="Partial review", stderr=secret + "\x1b[31m"
    )
    monkeypatch.setattr("subprocess.run", Mock(return_value=process))
    result = adapter_review.run_ai_review(adapter, agent="codex")
    captured = capsys.readouterr()
    _assert_clean(result + captured.out + captured.err, secret)


def test_valid_structural_ai_and_save_path(
    adapter: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    passed, structural = adapter_review.run_structural_validation(adapter)
    assert passed is True

    async def fake_backend(*args, **kwargs) -> str:
        return "Fake AI review"

    monkeypatch.setattr(adapter_review, "_run_claude_review_async", fake_backend)
    ai = adapter_review.run_ai_review(adapter)
    output = tmp_path / "report.md"
    adapter_review.save_review("adapter", structural, ai, output)
    report = output.read_text()
    assert structural in report
    assert "Fake AI review" in report
