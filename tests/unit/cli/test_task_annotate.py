import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from harbor.cli.annotator import annotator as annotator_module
from harbor.cli.annotator.annotator import (
    ANNOTATE_TASK_TEMPLATE_DIR,
    AnnotateOutput,
    AnnotateResult,
    Annotator,
    _build_file_tree,
    _extract_annotate_result,
    _write_results,
    assemble_annotate_task,
)
from harbor.models.task.task import Task


def _make_task_dir(tmp_path: Path, name: str = "task") -> Path:
    task_dir = tmp_path / name
    task_dir.mkdir()
    (task_dir / "instruction.md").write_text("Do the thing.")
    (task_dir / "task.toml").write_text(
        'schema_version = "1.4"\n\n'
        "[task]\n"
        'name = "harbor/task"\n'
        'description = "Old description."\n'
    )
    env = task_dir / "environment"
    env.mkdir()
    (env / "Dockerfile").write_text("FROM ubuntu:22.04\n")
    tests = task_dir / "tests"
    tests.mkdir()
    (tests / "test.sh").write_text("#!/bin/bash\nexit 0\n")
    return task_dir


def _assemble(tmp_path: Path) -> Path:
    return assemble_annotate_task(
        task_dir=_make_task_dir(tmp_path),
        output_schema=AnnotateOutput.model_json_schema(),
        dest=tmp_path / "work" / "annotate-task",
    )


def _make_invalid_file(path: Path, kind: str, target: Path) -> None:
    if path.exists():
        path.unlink()
    if kind == "fifo":
        if not hasattr(os, "mkfifo"):
            pytest.skip("FIFOs are unavailable")
        os.mkfifo(path)
    elif kind == "oversized":
        with path.open("wb") as stream:
            stream.truncate(4 * 1024 * 1024 + 1)
    elif kind == "symlink":
        target.write_text("fixture")
        path.symlink_to(target)
    elif kind == "dangling":
        path.symlink_to(target)
    elif kind == "directory":
        path.mkdir()
    else:
        raise AssertionError(kind)


class TestAnnotator:
    @pytest.mark.unit
    @pytest.mark.parametrize("field", ["n_concurrent", "n_attempts"])
    @pytest.mark.parametrize("value", [0, -1])
    def test_invalid_counts(self, field, value):
        with pytest.raises(ValueError, match=field):
            Annotator([], **{field: value})

    @pytest.mark.unit
    @pytest.mark.parametrize("field", ["agent", "model", "job_name", "agent_env"])
    @pytest.mark.parametrize("value", ["", " ", "two words", "a\nb", "a\0b", "a\x7fb"])
    def test_invalid_strings(self, field, value):
        secret = "fixture-sensitive-value"
        arg = {value: secret} if field == "agent_env" else value
        with pytest.raises(ValueError, match=field) as error:
            Annotator([], **{field: arg})
        assert secret not in str(error.value)

    @pytest.mark.unit
    def test_env_key_cannot_contain_equals(self):
        with pytest.raises(ValueError, match="agent_env") as error:
            Annotator([], agent_env={"A=B": "fixture-sensitive-value"})
        assert "fixture-sensitive-value" not in str(error.value)

    @pytest.mark.unit
    def test_env_value_cannot_contain_nul(self):
        with pytest.raises(ValueError, match="agent_env") as error:
            Annotator([], agent_env={"TOKEN": "fixture-sensitive-value\0"})
        assert "fixture-sensitive-value" not in str(error.value)

    @pytest.mark.unit
    @pytest.mark.parametrize("value", ["a/b", "a\\b", "..", ".", "C:folder"])
    def test_job_name_is_a_directory_component(self, value):
        with pytest.raises(ValueError, match="job_name"):
            Annotator([], job_name=value)

    @pytest.mark.unit
    @pytest.mark.asyncio
    async def test_run_sanitizes_names_preserves_mapping_and_cleans_up(
        self, tmp_path, monkeypatch
    ):
        source = _make_task_dir(tmp_path, "-task with [punctuation]")
        skipped = _make_task_dir(tmp_path, "already-annotated")
        (skipped / "README.md").write_text("Already annotated")
        wrapper_paths = []

        async def fake_job(**kwargs):
            wrapper_paths.extend(kwargs["wrappers"])
            [wrapper] = wrapper_paths
            assert re.fullmatch(r"annotate-0-[a-zA-Z0-9_-]+", wrapper.name)
            assert kwargs["source_task_by_wrapper"] == {
                str(wrapper.resolve()): source.resolve()
            }
            assert kwargs["model"] == "provider/model"
            assert kwargs["agent_env"] == {"TOKEN": "value with spaces\nand lines"}
            assert kwargs["job_name"] == "job:fixture"
            assert (wrapper / "environment" / "task" / "instruction.md").is_file()
            return AnnotateResult(annotated=1, job_dir=tmp_path / "job")

        monkeypatch.setattr(annotator_module, "_run_annotate_job", fake_job)
        result = await Annotator(
            [source, skipped],
            model="provider/model",
            agent_env={"TOKEN": "value with spaces\nand lines"},
            job_name="job:fixture",
        ).run()
        assert (result.annotated, result.skipped, result.failed) == (1, 1, 0)
        assert result.job_dir == tmp_path / "job"
        assert wrapper_paths and not wrapper_paths[0].parent.exists()
        assert (skipped / "README.md").read_text() == "Already annotated"

    @pytest.mark.unit
    @pytest.mark.asyncio
    @pytest.mark.parametrize("stage", ["assembly", "job"])
    async def test_run_cleans_up_after_error(self, tmp_path, monkeypatch, stage):
        source = _make_task_dir(tmp_path)
        task_dirs = [source]
        if stage == "assembly":
            invalid = _make_task_dir(tmp_path, "invalid")
            (invalid / "task.toml").unlink()
            task_dirs.append(invalid)

        async def failing_job(**kwargs):
            assert kwargs["wrappers"][0].is_dir()
            raise RuntimeError("fixture job failed")

        monkeypatch.setattr(annotator_module, "_run_annotate_job", failing_job)
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
        expected = FileNotFoundError if stage == "assembly" else RuntimeError
        with pytest.raises(expected):
            await Annotator(task_dirs).run()
        assert not list(tmp_path.glob("harbor-annotate-*"))

    @pytest.mark.unit
    @pytest.mark.asyncio
    async def test_run_can_overwrite(self, tmp_path, monkeypatch):
        from harbor.job import Job

        source = _make_task_dir(tmp_path)
        (source / "README.md").write_text("Old readme")
        job_dir = tmp_path / "job"
        trial_name = "annotate-trial"
        artifacts = job_dir / trial_name / "artifacts"
        artifacts.mkdir(parents=True)
        (artifacts / "annotate-result.json").write_text(
            json.dumps({"readme": "New readme", "description": "New description"})
        )

        async def create(config):
            [wrapper] = config.tasks
            trial_result = _fake_trial_result()
            trial_result.config = SimpleNamespace(task=wrapper)
            trial_result.trial_name = trial_name

            async def run():
                return SimpleNamespace(trial_results=[trial_result])

            return SimpleNamespace(job_dir=job_dir, run=run)

        monkeypatch.setattr(Job, "create", create)
        result = await Annotator([source], overwrite=True).run()
        assert (result.annotated, result.skipped, result.failed) == (1, 0, 0)
        assert (source / "README.md").read_text() == "New readme"
        assert 'description = "New description"' in (source / "task.toml").read_text()


class TestBuildFileTree:
    @pytest.mark.unit
    def test_returns_file_listing(self, tmp_path):
        task_dir = _make_task_dir(tmp_path)
        tree = _build_file_tree(task_dir)
        assert "instruction.md" in tree
        assert "task.toml" in tree
        assert "tests/test.sh" in tree

    @pytest.mark.unit
    def test_empty_dir_returns_no_files(self, tmp_path):
        empty_dir = tmp_path / "empty"
        empty_dir.mkdir()
        assert _build_file_tree(empty_dir) == "No files found"


class TestAssembleAnnotateTask:
    @pytest.mark.unit
    def test_wrapper_is_valid_task_dir(self, tmp_path):
        assert Task.is_valid_dir(_assemble(tmp_path))

    @pytest.mark.unit
    def test_layout(self, tmp_path):
        wrapper = _assemble(tmp_path)
        assert (wrapper / "task.toml").is_file()
        assert (wrapper / "instruction.md").is_file()
        assert (wrapper / "environment" / "task" / "instruction.md").is_file()
        assert (wrapper / "tests" / "test.sh").is_file()
        assert (wrapper / "tests" / "validate.py").is_file()

    @pytest.mark.unit
    def test_instruction_contains_tree_path_and_contract(self, tmp_path):
        wrapper = _assemble(tmp_path)
        instruction = (wrapper / "instruction.md").read_text()
        assert "/app/task" in instruction
        assert "tests/test.sh" in instruction
        assert "annotate-result.json" in instruction
        assert "<output_schema>" in instruction

    @pytest.mark.unit
    def test_git_dir_excluded_from_copy(self, tmp_path):
        task_dir = _make_task_dir(tmp_path)
        (task_dir / ".git").mkdir()
        (task_dir / ".git" / "HEAD").write_text("ref: refs/heads/main")
        wrapper = assemble_annotate_task(
            task_dir=task_dir,
            output_schema=AnnotateOutput.model_json_schema(),
            dest=tmp_path / "work" / "annotate-task",
        )
        assert not (wrapper / "environment" / "task" / ".git").exists()

    @pytest.mark.unit
    def test_git_named_source_root_still_validates_assets(self, tmp_path):
        source = _make_task_dir(tmp_path, ".git")
        _make_invalid_file(
            source / "environment" / "asset", "fifo", tmp_path / "marker"
        )
        with pytest.raises(ValueError, match="regular file"):
            assemble_annotate_task(
                source, AnnotateOutput.model_json_schema(), tmp_path / "wrapper"
            )

    @pytest.mark.unit
    @pytest.mark.parametrize("name", ["task.toml", "instruction.md"])
    @pytest.mark.parametrize(
        "kind", ["fifo", "oversized", "symlink", "dangling", "directory"]
    )
    def test_rejects_unsafe_metadata(self, tmp_path, name, kind):
        source = _make_task_dir(tmp_path)
        _make_invalid_file(source / name, kind, tmp_path / "marker")
        with pytest.raises(ValueError):
            assemble_annotate_task(
                source, AnnotateOutput.model_json_schema(), tmp_path / "wrapper"
            )

    @pytest.mark.unit
    @pytest.mark.parametrize("kind", ["fifo", "symlink", "directory-link", "cycle"])
    def test_rejects_unsafe_nested_assets(self, tmp_path, kind):
        source = _make_task_dir(tmp_path)
        nested = source / "environment" / "nested"
        nested.mkdir()
        asset = nested / "asset"
        if kind == "directory-link":
            target = tmp_path / "fixture-dir"
            target.mkdir()
            asset.symlink_to(target, target_is_directory=True)
        elif kind == "cycle":
            asset.symlink_to(nested, target_is_directory=True)
        else:
            _make_invalid_file(asset, kind, tmp_path / "marker")
        with pytest.raises(ValueError):
            assemble_annotate_task(
                source, AnnotateOutput.model_json_schema(), tmp_path / "wrapper"
            )

    @pytest.mark.unit
    def test_regular_large_assets_and_internal_links_are_copied(self, tmp_path):
        source = _make_task_dir(tmp_path)
        asset = source / "environment" / "asset"
        with asset.open("wb") as stream:
            stream.truncate(4 * 1024 * 1024 + 1)
        (source / "environment" / "alias").symlink_to(asset.name)
        wrapper = assemble_annotate_task(
            source, AnnotateOutput.model_json_schema(), tmp_path / "wrapper"
        )
        copied = wrapper / "environment" / "task" / "environment"
        assert (copied / "asset").stat().st_size == asset.stat().st_size
        assert (copied / "alias").stat().st_size == asset.stat().st_size
        assert not (copied / "alias").is_symlink()

    @pytest.mark.unit
    @pytest.mark.parametrize(
        ("config", "instruction"),
        [
            ('[[steps]]\nname = "step"\n', "steps/step/instruction.md"),
            ("[agents.seat]\n", "instructions/seat.md"),
        ],
    )
    def test_tasks_without_top_level_instruction(self, tmp_path, config, instruction):
        source = _make_task_dir(tmp_path)
        (source / "instruction.md").unlink()
        with (source / "task.toml").open("a") as stream:
            stream.write(config)
        instruction_path = source / instruction
        instruction_path.parent.mkdir(parents=True)
        instruction_path.write_text("Fixture instruction")
        wrapper = assemble_annotate_task(
            source, AnnotateOutput.model_json_schema(), tmp_path / "wrapper"
        )
        copied = wrapper / "environment" / "task"
        assert (copied / instruction).read_text() == "Fixture instruction"
        assert not (copied / "instruction.md").exists()

    @pytest.mark.unit
    @pytest.mark.parametrize("dest", ["source", "ancestor", "descendant"])
    def test_rejects_overlapping_destination(self, tmp_path, dest):
        source = _make_task_dir(tmp_path)
        destination = {
            "source": source,
            "ancestor": tmp_path,
            "descendant": source / "wrapper",
        }[dest]
        with pytest.raises(ValueError, match="overlap"):
            assemble_annotate_task(
                source, AnnotateOutput.model_json_schema(), destination
            )
        assert (source / "instruction.md").read_text() == "Do the thing."


def _run_validate(tmp_path: Path, result: object) -> tuple[int, str]:
    import shutil

    work = tmp_path / "validate-run"
    work.mkdir()
    shutil.copy(
        ANNOTATE_TASK_TEMPLATE_DIR / "tests" / "validate.py", work / "validate.py"
    )
    result_path = work / "annotate-result.json"
    if result is not None:
        result_path.write_text(
            result if isinstance(result, str) else json.dumps(result)
        )
    proc = subprocess.run(
        [sys.executable, str(work / "validate.py"), str(result_path)],
        capture_output=True,
        text=True,
    )
    return proc.returncode, proc.stdout


class TestValidateScript:
    @pytest.mark.unit
    def test_valid_result_passes(self, tmp_path):
        code, _ = _run_validate(
            tmp_path, {"readme": "# Task\n", "description": "Evaluates X."}
        )
        assert code == 0

    @pytest.mark.unit
    def test_missing_file_fails(self, tmp_path):
        code, out = _run_validate(tmp_path, None)
        assert code == 1
        assert "missing result file" in out

    @pytest.mark.unit
    def test_invalid_json_fails(self, tmp_path):
        code, out = _run_validate(tmp_path, "{not json")
        assert code == 1
        assert "invalid JSON" in out

    @pytest.mark.unit
    def test_empty_field_fails(self, tmp_path):
        code, out = _run_validate(tmp_path, {"readme": "", "description": "x"})
        assert code == 1
        assert "readme must be a non-empty string" in out

    @pytest.mark.unit
    def test_extra_key_fails(self, tmp_path):
        code, out = _run_validate(
            tmp_path,
            {"readme": "# Task", "description": "x", "extra": "nope"},
        )
        assert code == 1
        assert "unexpected key: extra" in out


def _fake_trial_result(reward: float | None = 1, exception: bool = False):
    return SimpleNamespace(
        exception_info=(
            SimpleNamespace(exception_type="RuntimeError", exception_message="boom")
            if exception
            else None
        ),
        verifier_result=(
            SimpleNamespace(rewards={"reward": reward}) if reward is not None else None
        ),
    )


class TestExtractAnnotateResult:
    @pytest.mark.unit
    def test_success(self, tmp_path):
        trial_dir = tmp_path / "trial"
        (trial_dir / "artifacts").mkdir(parents=True)
        (trial_dir / "artifacts" / "annotate-result.json").write_text(
            json.dumps({"readme": "# Task", "description": "Evaluates X."})
        )
        result = _extract_annotate_result(_fake_trial_result(), trial_dir)
        assert result.readme == "# Task"
        assert result.description == "Evaluates X."

    @pytest.mark.unit
    def test_trial_exception_raises(self, tmp_path):
        with pytest.raises(RuntimeError, match="boom"):
            _extract_annotate_result(
                _fake_trial_result(exception=True), tmp_path / "trial"
            )

    @pytest.mark.unit
    def test_zero_reward_raises_with_verifier_output(self, tmp_path):
        trial_dir = tmp_path / "trial"
        (trial_dir / "verifier").mkdir(parents=True)
        (trial_dir / "verifier" / "test-stdout.txt").write_text("missing readme")
        with pytest.raises(ValueError, match="missing readme"):
            _extract_annotate_result(_fake_trial_result(reward=0), trial_dir)

    @pytest.mark.unit
    @pytest.mark.parametrize(
        ("relative_path", "reward"),
        [
            ("artifacts/annotate-result.json", 1),
            ("verifier/test-stdout.txt", 0),
        ],
    )
    @pytest.mark.parametrize(
        "kind", ["fifo", "oversized", "symlink", "dangling", "directory"]
    )
    def test_rejects_unsafe_trial_files(self, tmp_path, relative_path, reward, kind):
        trial_dir = tmp_path / "trial"
        path = trial_dir / relative_path
        path.parent.mkdir(parents=True)
        _make_invalid_file(path, kind, tmp_path / "marker")
        with pytest.raises(ValueError, match="regular file|Symbolic links"):
            _extract_annotate_result(_fake_trial_result(reward=reward), trial_dir)

    @pytest.mark.unit
    @pytest.mark.parametrize(
        ("directory", "filename", "reward"),
        [
            ("artifacts", "annotate-result.json", 1),
            ("verifier", "test-stdout.txt", 0),
        ],
    )
    def test_rejects_redirected_trial_subdirectories(
        self, tmp_path, directory, filename, reward
    ):
        trial_dir = tmp_path / "trial"
        trial_dir.mkdir()
        fixture = tmp_path / "fixture"
        fixture.mkdir()
        (fixture / filename).write_text("fixture")
        (trial_dir / directory).symlink_to(fixture, target_is_directory=True)
        with pytest.raises(ValueError, match="symlinks"):
            _extract_annotate_result(_fake_trial_result(reward=reward), trial_dir)

    @pytest.mark.unit
    def test_rejects_redirected_trial_root(self, tmp_path):
        fixture = tmp_path / "fixture"
        fixture.mkdir()
        trial_dir = tmp_path / "trial"
        trial_dir.symlink_to(fixture, target_is_directory=True)
        with pytest.raises(ValueError, match="Symbolic links"):
            _extract_annotate_result(_fake_trial_result(), trial_dir)

    @pytest.mark.unit
    def test_missing_result_has_diagnostic(self, tmp_path):
        trial_dir = tmp_path / "trial"
        trial_dir.mkdir()
        with pytest.raises(ValueError, match="no verifier output"):
            _extract_annotate_result(_fake_trial_result(), trial_dir)


class TestWriteResults:
    @pytest.mark.unit
    def test_writes_readme_and_description(self, tmp_path):
        task_dir = _make_task_dir(tmp_path)
        _write_results(
            task_dir,
            AnnotateOutput(readme="# New README\n", description="New description."),
        )
        assert (task_dir / "README.md").read_text() == "# New README\n"
        assert (
            'description = "New description."' in (task_dir / "task.toml").read_text()
        )

    @pytest.mark.unit
    @pytest.mark.parametrize("name", ["README.md", "task.toml"])
    @pytest.mark.parametrize("kind", ["fifo", "symlink", "dangling", "directory"])
    def test_rejects_unsafe_writeback(self, tmp_path, name, kind):
        task_dir = _make_task_dir(tmp_path)
        config_path = task_dir / "task.toml"
        old_config = config_path.read_text()
        marker = tmp_path / "marker"
        _make_invalid_file(task_dir / name, kind, marker)
        with pytest.raises(ValueError):
            _write_results(
                task_dir,
                AnnotateOutput(readme="New readme", description="New description"),
            )
        if name == "README.md":
            assert config_path.read_text() == old_config
        else:
            assert not (task_dir / "README.md").exists()
        if kind == "symlink":
            assert marker.read_text() == "fixture"

    @pytest.mark.unit
    def test_writeback_does_not_mutate_other_hardlink_names(self, tmp_path):
        task_dir = _make_task_dir(tmp_path)
        config_path = task_dir / "task.toml"
        marker = tmp_path / "original.toml"
        marker.hardlink_to(config_path)
        original = marker.read_text()
        _write_results(
            task_dir, AnnotateOutput(readme="New readme", description="New description")
        )
        assert marker.read_text() == original
        assert 'description = "New description"' in config_path.read_text()
