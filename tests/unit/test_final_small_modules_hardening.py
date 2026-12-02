import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from harbor.agents.installed.node_install import nvm_node_install_snippet
from harbor.models.verifier.result import VerifierResult

CLI_DIR = Path(__file__).resolve().parents[2] / "src" / "harbor" / "cli"
VALIDATOR = CLI_DIR / "annotator" / "annotate-task-template" / "tests" / "validate.py"
METRIC = CLI_DIR / "template-metric" / "metric.py"


@pytest.mark.parametrize("major", [0, -1, True, "22", 22.5])
def test_node_major_must_be_a_positive_integer(major):
    with pytest.raises(ValueError, match="positive integer"):
        nvm_node_install_snippet(major)


@pytest.mark.parametrize(
    ("fail_at", "standalone"),
    [
        ("", False),
        ("download", False),
        ("installer", False),
        ("install", True),
        ("alias", True),
        ("npm", True),
    ],
)
def test_node_install_only_continues_on_success(tmp_path, fail_at, standalone):
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("The Node installer targets Bash environments")
    nvm_dir = tmp_path / ".nvm"
    nvm_dir.mkdir()
    (nvm_dir / "nvm.sh").write_text(
        'nvm() { echo "$*"; test "$FAIL_AT" != "$1"; }\nreturn 1\n'
    )
    setup = """\
set -eu
curl() {
    echo ': > "$HOME/installer-ran"'
    printf '%s\\n' 'test -z "${NODE_VERSION+x}" && test "$FAIL_AT" != installer'
    test "$FAIL_AT" != download
}
nvm() { :; }
npm() { test "$FAIL_AT" != npm; }
"""
    snippet = nvm_node_install_snippet(24)
    caller = (
        f"if false; then :; else {snippet}; fi\n" if standalone else snippet + " && "
    )
    proc = subprocess.run(
        [bash, "-c", setup + caller + 'nvm current && echo "continued:$NODE_VERSION"'],
        env={
            "HOME": str(tmp_path),
            "PATH": os.pathsep.join((str(Path(bash).parent), os.defpath)),
            "NODE_VERSION": "original",
            "FAIL_AT": fail_at,
        },
        capture_output=True,
        text=True,
    )
    assert (tmp_path / "installer-ran").exists() == (fail_at != "download")
    if fail_at:
        assert proc.returncode != 0
        assert "continued" not in proc.stdout
    else:
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.splitlines() == [
            "install 24",
            "alias default 24",
            "current",
            "continued:original",
        ]


def run_script(script, *args):
    return subprocess.run(
        [sys.executable, script, *args], capture_output=True, text=True
    )


@pytest.mark.parametrize("extra_arg", [False, True])
def test_annotation_validator_requires_one_path(tmp_path, extra_arg):
    result = tmp_path / "result.json"
    result.write_text('{"readme":"# Task","description":"Example"}')
    proc = run_script(VALIDATOR, *([result, "extra"] if extra_arg else []))
    assert proc.returncode == 2
    assert "usage" in (proc.stdout + proc.stderr).lower()


@pytest.mark.parametrize("directory", [False, True], ids=["invalid-utf8", "directory"])
def test_annotation_validator_reports_read_failures(tmp_path, directory):
    result = tmp_path / "result.json"
    if directory:
        result.mkdir()
    else:
        result.write_bytes(b"\xff")
    proc = run_script(VALIDATOR, result)
    assert proc.returncode == 1
    assert (proc.stdout + proc.stderr).strip()
    assert "Traceback" not in proc.stderr


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([], 0),
        ([None, {"reward": 1}, {"reward": 0.5}], 0.5),
        ([{"reward": 1e16}, {"reward": 1}, {"reward": -1e16}], 1 / 3),
        ([{"reward": 1e308}, {"reward": 1e308}], 1e308),
    ],
)
def test_metric_mean_for_valid_rows(tmp_path, rows, expected):
    rewards, output = tmp_path / "rewards.jsonl", tmp_path / "metric.json"
    rewards.write_text("".join(json.dumps(row) + "\n" for row in rows))
    proc = run_script(METRIC, "-i", rewards, "-o", output)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(output.read_text()) == {"mean": expected}


@pytest.mark.parametrize(
    "row",
    [
        b"",
        b"{",
        b"\xff",
        b"[0]",
        b"{}",
        b'{"a":0,"b":1}',
        b'{"a":"1"}',
        b'{"a":true}',
        b'{"a":1e309}',
    ],
)
def test_metric_identifies_invalid_row_without_writing_output(tmp_path, row):
    rewards, output = tmp_path / "rewards.jsonl", tmp_path / "metric.json"
    rewards.write_bytes(b"null\n" + row + b"\n")
    proc = run_script(METRIC, "-i", rewards, "-o", output)
    assert proc.returncode != 0
    assert "line 2" in proc.stderr.lower()
    assert not output.exists()


@pytest.mark.parametrize("reward", [float("nan"), float("inf"), float("-inf")])
def test_verifier_result_rejects_nonfinite_rewards(reward):
    with pytest.raises(ValidationError, match="finite"):
        VerifierResult(rewards={"score": reward})
