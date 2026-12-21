import subprocess
import sys
from pathlib import Path

import pytest

from harbor.utils.scripts import (
    ensure_acp_node_command,
    pinned_bin_wrapper_command,
    safe_bin_symlink_command,
)

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="ACP script helpers generate and execute Linux shell commands",
)


def _run(command: str, cwd: Path | None = None) -> None:
    subprocess.run(["bash", "-c", command], check=True, cwd=cwd)


@pytest.mark.unit
def test_safe_symlink_links_resolved_binary(tmp_path: Path) -> None:
    source = tmp_path / "nvm" / "node"
    source.parent.mkdir()
    source.write_text("#!/bin/sh\n")
    destination = tmp_path / "bin" / "node"
    destination.parent.mkdir()

    _run(safe_bin_symlink_command(str(source), str(destination)))

    assert destination.is_symlink()
    assert destination.resolve() == source.resolve()


@pytest.mark.unit
def test_safe_symlink_avoids_cycle_when_source_resolves_to_destination(
    tmp_path: Path,
) -> None:
    destination = tmp_path / "local" / "node"
    destination.parent.mkdir()
    destination.write_text("#!/bin/sh\n")
    alias = tmp_path / "system" / "node"
    alias.parent.mkdir()
    alias.symlink_to(destination)

    _run(safe_bin_symlink_command(str(alias), str(destination)))

    assert not destination.is_symlink()
    assert destination.read_text() == "#!/bin/sh\n"


@pytest.mark.unit
def test_safe_symlink_preserves_existing_link_when_source_is_destination(
    tmp_path: Path,
) -> None:
    source = tmp_path / "system" / "node"
    source.parent.mkdir()
    source.write_text("#!/bin/sh\n")
    destination = tmp_path / "local" / "node"
    destination.parent.mkdir()
    destination.symlink_to(source)

    _run(safe_bin_symlink_command(str(destination), str(destination)))

    assert destination.is_symlink()
    assert destination.resolve() == source.resolve()


@pytest.mark.unit
def test_pinned_wrapper_forwards_arguments_through_selected_interpreter(
    tmp_path: Path,
) -> None:
    interpreter = tmp_path / "node22"
    interpreter.write_text('#!/bin/sh\necho "interp:$@"\n')
    interpreter.chmod(0o755)
    target = tmp_path / "acpx.js"
    target.write_text("// entry\n")
    destination = tmp_path / "acpx"

    _run(pinned_bin_wrapper_command(str(interpreter), str(target), str(destination)))
    result = subprocess.run(
        [str(destination), "prompt", "hello world"],
        check=True,
        capture_output=True,
        text=True,
    )

    assert result.stdout.strip() == f"interp:{target} prompt hello world"


@pytest.mark.unit
def test_pinned_wrapper_does_not_overwrite_target_when_destination_resolves_to_it(
    tmp_path: Path,
) -> None:
    interpreter = tmp_path / "node22"
    interpreter.write_text("#!/bin/sh\n")
    target = tmp_path / "lib" / "cli.js"
    target.parent.mkdir()
    target.write_text("// entry\n")
    destination = tmp_path / "bin" / "acpx"
    destination.parent.mkdir()
    destination.symlink_to(target)

    _run(
        pinned_bin_wrapper_command(str(interpreter), str(destination), str(destination))
    )

    assert destination.is_symlink()
    assert target.read_text() == "// entry\n"


@pytest.mark.unit
def test_pinned_wrapper_replaces_stale_symlink_without_overwriting_its_target(
    tmp_path: Path,
) -> None:
    interpreter = tmp_path / "node22"
    interpreter.write_text('#!/bin/sh\necho "interp:$@"\n')
    interpreter.chmod(0o755)
    target = tmp_path / "acpx.js"
    target.write_text("// entry\n")
    stale_target = tmp_path / "stale.js"
    stale_target.write_text("// stale\n")
    destination = tmp_path / "bin" / "acpx"
    destination.parent.mkdir()
    destination.symlink_to(stale_target)

    _run(pinned_bin_wrapper_command(str(interpreter), str(target), str(destination)))
    result = subprocess.run(
        [str(destination), "hello"],
        check=True,
        capture_output=True,
        text=True,
    )

    assert not destination.is_symlink()
    assert stale_target.read_text() == "// stale\n"
    assert result.stdout.strip() == f"interp:{target} hello"


@pytest.mark.unit
@pytest.mark.parametrize(
    "fragment",
    [
        pytest.param("single'quote", id="single-quote"),
        pytest.param('double"quote', id="double-quote"),
        pytest.param("dollar-$HOME", id="dollar"),
        pytest.param("backtick-`touch injected-backtick`", id="backtick"),
        pytest.param("space path", id="space"),
        pytest.param(r"back\slash", id="backslash"),
        pytest.param("semi;touch injected-semicolon", id="semicolon"),
        pytest.param(
            "substitution-$(touch injected-substitution)", id="command-substitution"
        ),
    ],
)
def test_pinned_wrapper_treats_hostile_paths_and_arguments_literally(
    tmp_path: Path, fragment: str
) -> None:
    interpreter = tmp_path / f"node-{fragment}"
    interpreter.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
    interpreter.chmod(0o755)
    target = tmp_path / f"target-{fragment}.js"
    target.write_text("// entry\n")
    destination = tmp_path / f"wrapper-{fragment}"

    _run(
        pinned_bin_wrapper_command(str(interpreter), str(target), str(destination)),
        cwd=tmp_path,
    )
    arguments = [
        "prompt",
        "hello world",
        r"back\slash argument",
        "$(touch injected-argument-substitution)",
        "`touch injected-argument-backtick`",
    ]
    result = subprocess.run(
        [str(destination), *arguments],
        check=True,
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )

    assert result.stdout.splitlines() == [str(target), *arguments]
    assert list(tmp_path.glob("injected-*")) == []


@pytest.mark.unit
@pytest.mark.parametrize("argument", ["interpreter", "target", "dest"])
@pytest.mark.parametrize("bad_char", ["\x00", "\r", "\n"], ids=["nul", "cr", "lf"])
def test_pinned_wrapper_rejects_invalid_path_characters(
    argument: str, bad_char: str
) -> None:
    values = {"interpreter": "node", "target": "target.js", "dest": "wrapper"}
    values[argument] = f"bad{bad_char}path"

    with pytest.raises(ValueError, match=argument):
        pinned_bin_wrapper_command(**values)


@pytest.mark.unit
@pytest.mark.parametrize("argument", ["source", "dest"])
@pytest.mark.parametrize("bad_char", ["\x00", "\r", "\n"], ids=["nul", "cr", "lf"])
def test_safe_symlink_rejects_invalid_path_characters(
    argument: str, bad_char: str
) -> None:
    values = {"source": "node", "dest": "wrapper"}
    values[argument] = f"bad{bad_char}path"

    with pytest.raises(ValueError, match=argument):
        safe_bin_symlink_command(**values)


def _node_bootstrap_marker(tmp_path: Path, version: str | None) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if version is not None:
        node = bin_dir / "node"
        node.write_text(f'#!/bin/sh\necho "{version}"\n')
        node.chmod(0o755)
    marker = tmp_path / "curl-invoked"
    curl = bin_dir / "curl"
    curl.write_text(
        "#!/bin/sh\n"
        f'touch "{marker}"\n'
        "cat <<'INSTALL'\n"
        'mkdir -p "$HOME/.nvm"\n'
        "printf 'nvm() { :; }\\n' > \"$HOME/.nvm/nvm.sh\"\n"
        "INSTALL\n"
    )
    curl.chmod(0o755)
    subprocess.run(
        ["bash", "-c", "set -euo pipefail; " + ensure_acp_node_command()],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path / "home")},
        capture_output=True,
        check=True,
    )
    return marker


@pytest.mark.unit
def test_acp_node_reuses_modern_node(tmp_path: Path) -> None:
    assert not _node_bootstrap_marker(tmp_path, "v22.14.0").exists()


@pytest.mark.unit
@pytest.mark.parametrize("version", ["v18.19.0", None])
def test_acp_node_bootstraps_old_or_missing_node(
    tmp_path: Path, version: str | None
) -> None:
    assert _node_bootstrap_marker(tmp_path, version).exists()
