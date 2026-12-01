import json
import runpy
import sys
from pathlib import Path

import pytest

from harbor.compile import Compiler
from harbor.compile.compiler import (
    PROMOTE_REWARD_ARTIFACT_TEMPLATE_PATH,
    _validate_source_tree,
)
from harbor.models.compile import (
    CompileAutoVerifierConfig,
    CompileConfig,
    CompileEnvironment,
    CompileInstruction,
    CompileVerifier,
)


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CompileConfig:
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    return CompileConfig(
        output_dir=tmp_path / "compiled",
        instructions=[CompileInstruction(text="Read the input.")],
    )


@pytest.fixture(params=["template", "environment", "verifier", "directory-input"])
def source_tree(request: pytest.FixtureRequest, config: CompileConfig) -> Path:
    tree = Path("bundle")
    tree.mkdir()
    if request.param == "template":
        config.task_template = tree
    elif request.param == "environment":
        config.environments = [CompileEnvironment(path=tree)]
    elif request.param == "verifier":
        (tree / "test.sh").write_text("#!/bin/sh\nexit 0\n")
        config.verifiers = [CompileVerifier(path=tree)]
    else:
        config.environments = [CompileEnvironment(paths=[str(tree)])]
    return tree


def test_rejects_tree_escape_before_copy(
    tmp_path: Path, config: CompileConfig, source_tree: Path
):
    outside = tmp_path / "private.txt"
    outside.write_text("outside fixture\n")
    nested = source_tree / "nested"
    nested.mkdir()
    (nested / outside.name).symlink_to(outside)

    with pytest.raises(ValueError):
        Compiler(config).compile()
    assert not list((tmp_path / "compiled").rglob(outside.name))


def test_skips_git_while_copying_tree(config: CompileConfig, source_tree: Path):
    nested = source_tree / "nested"
    git_dir = nested / ".git"
    git_dir.mkdir(parents=True)
    (git_dir / "ignored").symlink_to("missing")
    (nested / "public.txt").write_text("keep\n")
    (nested / "alias.txt").symlink_to("public.txt")

    (task,) = Compiler(config).compile()
    (public,) = task.rglob("public.txt")
    assert public.read_text() == "keep\n"
    assert public.with_name("alias.txt").read_text() == "keep\n"
    assert not list(task.rglob(".git"))


@pytest.mark.parametrize("pattern", ["private.txt", "*.txt", "group-*/private.txt"])
def test_rejects_raw_input_escape(tmp_path: Path, config: CompileConfig, pattern: str):
    inputs = Path("inputs")
    inputs.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "private.txt"
    secret.write_text("outside fixture\n")
    if pattern.startswith("group-"):
        (inputs / "group-one").symlink_to(outside, target_is_directory=True)
    else:
        (inputs / secret.name).symlink_to(secret)
    config.environments = [CompileEnvironment(paths=[str(inputs / pattern)])]

    with pytest.raises(ValueError):
        Compiler(config).compile()
    assert not list((tmp_path / "compiled").rglob(secret.name))


def test_rejects_dangling_match_alongside_regular_match(config: CompileConfig):
    Path("good.txt").write_text("present\n")
    Path("dangling.txt").symlink_to("missing")
    config.environments = [CompileEnvironment(paths=["*.txt"])]
    with pytest.raises(ValueError):
        Compiler(config).compile()


def test_glob_keeps_regular_files_and_safe_links(config: CompileConfig):
    data = Path("inputs/data")
    data.mkdir(parents=True)
    (data / "one.dat").write_text("one")
    (data / "two.txt").write_text("two")
    (data / "alias.dat").symlink_to("two.txt")
    (data.parent / "group-one").symlink_to("data", target_is_directory=True)
    config.environments = [CompileEnvironment(paths=["inputs/group-*/*.dat"])]

    (task,) = Compiler(config).compile()
    copied = {p.name: p.read_text() for p in (task / "environment").iterdir()}
    assert copied == {"one.dat": "one", "two.txt": "two"}


@pytest.mark.parametrize(("depth", "entries"), [(1, 100), (128, 4)])
def test_source_tree_limits(tmp_path: Path, depth: int, entries: int):
    leaf = tmp_path / "a" / "b" / "c"
    leaf.mkdir(parents=True)
    for name in ("one", "two", "three"):
        (leaf / name).touch()
    with pytest.raises(ValueError):
        _validate_source_tree(tmp_path, max_depth=depth, max_entries=entries)


@pytest.mark.parametrize("target", ["..", "missing"], ids=["cycle", "dangling"])
def test_source_tree_rejects_invalid_directory_link(tmp_path: Path, target: str):
    child = tmp_path / "child"
    child.mkdir()
    (child / "link").symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError):
        _validate_source_tree(tmp_path)


def test_duplicate_glob_basename(config: CompileConfig):
    for directory in (Path("a"), Path("b")):
        directory.mkdir()
        (directory / "foo.txt").write_text(directory.name)
    config.environments = [CompileEnvironment(paths=["a/*.txt", "b/foo.*"])]

    with pytest.raises(ValueError) as error:
        Compiler(config).compile()
    assert str(error.value) == "Duplicate compiled environment input name: foo.txt"


@pytest.mark.parametrize("field", ["required_artifacts", "reward_artifact"])
@pytest.mark.parametrize("invalid", ["", " \t", "a\nb", "a\rb", "a\x00b"])
def test_rejects_invalid_manifest(config: CompileConfig, field: str, invalid: str):
    auto = CompileAutoVerifierConfig(
        required_artifacts=["ok", invalid] if field == "required_artifacts" else ["ok"],
        reward_artifact=invalid if field == "reward_artifact" else "reward.json",
    )
    config.verifiers = [CompileVerifier(auto_verifier=auto)]
    with pytest.raises(ValueError):
        Compiler(config).compile()


def test_rejects_invalid_inherited_artifact(config: CompileConfig):
    config.artifacts = ["first\nsecond"]
    config.verifiers = [CompileVerifier(auto_verifier=CompileAutoVerifierConfig())]
    with pytest.raises(ValueError):
        Compiler(config).compile()


def _promote(source: Path, destination: Path, monkeypatch: pytest.MonkeyPatch):
    script = str(PROMOTE_REWARD_ARTIFACT_TEMPLATE_PATH)
    monkeypatch.setattr(sys, "argv", [script, str(source), str(destination)])
    with pytest.raises(SystemExit) as result:
        runpy.run_path(script, run_name="__main__")
    return result.value.code


@pytest.mark.parametrize(
    "payload",
    [
        '{"score": NaN}',
        '{"score": Infinity}',
        '{"score": -Infinity}',
        '{"score": NaN, "score": 1}',
        '{"score": 1e999}',
        '{"": 1}',
        '{"  ": 1}',
        '{"score": true}',
        '{"score": "1"}',
        "{}",
        "[]",
        pytest.param(None, id="symlink"),
    ],
)
def test_invalid_reward_leaves_destination_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: str | None
):
    source = tmp_path / "scores.json"
    if payload is None:
        original = tmp_path / "original.json"
        original.write_text('{"score": 1}')
        source.symlink_to(original)
    else:
        source.write_text(payload)
    destination = tmp_path / "reward.json"
    previous = b'{"prior": 1}\n'
    destination.write_bytes(previous)

    assert _promote(source, destination, monkeypatch) == 1
    assert destination.read_bytes() == previous


def test_promotes_numeric_reward(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    scores = {"count": 10**400, "accuracy": 0.75, "penalty": -1}
    source = tmp_path / "scores.json"
    source.write_text(json.dumps(scores))
    destination = tmp_path / "logs" / "reward.json"

    assert _promote(source, destination, monkeypatch) == 0
    assert json.loads(destination.read_text()) == scores
