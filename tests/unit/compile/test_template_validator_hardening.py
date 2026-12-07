import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
ANALYZE_VALIDATOR = ROOT / "src/harbor/analyze/analyze-task-template/tests/validate.py"
CHECK_VALIDATOR = ROOT / "src/harbor/analyze/check-task-template/tests/validate.py"
SCHEMA_VALIDATOR = (
    ROOT
    / "src/harbor/compile/compiled-task-template/tests/validate_artifact_schemas.py"
)
MAX_JSON_BYTES = 1024 * 1024
CHECKS_FILENAME = "artifact-schema-checks.json"
RESULT_CASES = [
    (
        ANALYZE_VALIDATOR,
        "analysis.json",
        {
            "summary": "done",
            "checks": {"quality": {"outcome": "pass", "explanation": "complete"}},
        },
    ),
    (
        CHECK_VALIDATOR,
        "check-result.json",
        {"quality": {"outcome": "pass", "explanation": "complete"}},
    ),
]


def run_validator(
    script: Path, argument: str, cwd: Path
) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(script), argument],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def assert_rejected(result: subprocess.CompletedProcess, diagnostic: str | None = None):
    assert result.returncode != 0
    assert "Traceback" not in result.stderr
    output = result.stdout + result.stderr
    assert output.strip()
    if diagnostic is not None:
        assert diagnostic in output


def result_fixture(tmp_path: Path, source: Path, result_name: str):
    workspace = tmp_path / "workspace"
    tests = workspace / "tests"
    tests.mkdir(parents=True)
    script = tests / "validate.py"
    shutil.copy(source, script)
    (tests / "criteria.json").write_text(json.dumps(["quality"]))
    return workspace, script, workspace / result_name


def compiled_fixture(tmp_path: Path):
    workspace = tmp_path / "workspace"
    tests = workspace / "tests"
    schemas = tests / "schemas"
    schemas.mkdir(parents=True)
    artifact = workspace / "artifact.json"
    schema = schemas / "schema-0001.json"
    checks = tests / CHECKS_FILENAME
    artifact.write_text(json.dumps({"name": "valid"}))
    schema.write_text(
        json.dumps(
            {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            }
        )
    )
    return workspace, tests, artifact, schema, checks


def write_checks(checks: Path, artifact: str, schema: str):
    checks.write_text(json.dumps([{"artifact_path": artifact, "schema_path": schema}]))


@pytest.mark.parametrize("source,result_name,result", RESULT_CASES)
def test_result_validator_accepts_legacy_relative_output(
    tmp_path, source, result_name, result
):
    workspace, script, result_path = result_fixture(tmp_path, source, result_name)
    result_path.write_text(json.dumps(result))

    completed = run_validator(script, result_name, workspace)

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert completed.stdout == ""


@pytest.mark.parametrize("source,result_name,result", RESULT_CASES)
@pytest.mark.parametrize(
    "content,diagnostic",
    [
        (b"{", "invalid result file"),
        (b"\xff", "invalid result file"),
        (b" " * (MAX_JSON_BYTES + 1), "exceeds 1 MiB"),
    ],
    ids=["malformed", "invalid-utf8", "oversized"],
)
def test_result_validator_rejects_unreadable_result_json(
    tmp_path, source, result_name, result, content, diagnostic
):
    workspace, script, result_path = result_fixture(tmp_path, source, result_name)
    result_path.write_bytes(content)

    assert_rejected(run_validator(script, result_name, workspace), diagnostic)


@pytest.mark.parametrize("source,result_name,result", RESULT_CASES)
@pytest.mark.parametrize(
    "content,diagnostic",
    [
        (b"{", "invalid criteria file"),
        (b"\xff", "invalid criteria file"),
        (b"{}", "array of strings"),
        (b'["quality", 1]', "array of strings"),
        (b" " * (MAX_JSON_BYTES + 1), "exceeds 1 MiB"),
    ],
    ids=["malformed", "invalid-utf8", "object", "non-string", "oversized"],
)
def test_result_validator_rejects_invalid_criteria(
    tmp_path, source, result_name, result, content, diagnostic
):
    workspace, script, result_path = result_fixture(tmp_path, source, result_name)
    result_path.write_text(json.dumps(result))
    (workspace / "tests/criteria.json").write_bytes(content)

    assert_rejected(run_validator(script, result_name, workspace), diagnostic)


@pytest.mark.parametrize("source,result_name,result", RESULT_CASES)
@pytest.mark.parametrize("absolute", [False, True], ids=["relative", "absolute"])
def test_result_validator_rejects_workspace_traversal(
    tmp_path, source, result_name, result, absolute
):
    workspace, script, _ = result_fixture(tmp_path, source, result_name)
    outside = tmp_path / result_name
    outside.write_text(json.dumps(result))
    argument = str(outside) if absolute else f"../{result_name}"

    assert_rejected(run_validator(script, argument, workspace), "escapes")


@pytest.mark.parametrize("source,result_name,result", RESULT_CASES)
def test_result_validator_rejects_symlink_escape(tmp_path, source, result_name, result):
    workspace, script, result_path = result_fixture(tmp_path, source, result_name)
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(result))
    result_path.symlink_to(outside)

    assert_rejected(run_validator(script, result_name, workspace), "escapes")


@pytest.mark.parametrize("source,result_name,result", RESULT_CASES)
def test_result_validator_handles_directory_and_unhashable_outcome(
    tmp_path, source, result_name, result
):
    workspace, script, result_path = result_fixture(tmp_path, source, result_name)
    assert_rejected(run_validator(script, result_name, workspace), "invalid result")
    result_path.mkdir()
    assert_rejected(run_validator(script, result_name, workspace), "invalid result")
    result_path.rmdir()
    invalid_result = json.loads(json.dumps(result))
    check = (
        invalid_result["checks"]["quality"]
        if "checks" in invalid_result
        else invalid_result["quality"]
    )
    check["outcome"] = []
    result_path.write_text(json.dumps(invalid_result))

    assert_rejected(run_validator(script, result_name, workspace), "outcome")


def test_compiled_validator_accepts_absolute_generated_schema_path(tmp_path):
    workspace, tests, artifact, schema, checks = compiled_fixture(tmp_path)
    write_checks(checks, artifact.name, str(schema))

    completed = run_validator(SCHEMA_VALIDATOR, str(checks), workspace)

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert completed.stdout == ""


def test_compiled_validator_anchors_relative_schema_to_checks_directory(tmp_path):
    workspace, tests, artifact, schema, checks = compiled_fixture(tmp_path)
    write_checks(checks, artifact.name, f"schemas/{schema.name}")

    completed = run_validator(SCHEMA_VALIDATOR, str(checks), workspace)

    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.parametrize(
    "content,diagnostic",
    [
        (b"{", "invalid checks file"),
        (b"\xff", "invalid checks file"),
        (b"{}", "JSON array"),
        (b"[null]", "check 0"),
        (b"[{}]", "check 0"),
        (b" " * (MAX_JSON_BYTES + 1), "exceeds 1 MiB"),
    ],
    ids=[
        "malformed",
        "invalid-utf8",
        "object",
        "null-check",
        "empty-check",
        "oversized",
    ],
)
def test_compiled_validator_rejects_invalid_checks(tmp_path, content, diagnostic):
    workspace, tests, artifact, schema, checks = compiled_fixture(tmp_path)
    checks.write_bytes(content)

    assert_rejected(run_validator(SCHEMA_VALIDATOR, str(checks), workspace), diagnostic)


@pytest.mark.parametrize("target", ["artifact", "schema"])
@pytest.mark.parametrize(
    "content,diagnostic",
    [
        (b"{", None),
        (b"\xff", None),
        (b" " * (MAX_JSON_BYTES + 1), "exceeds 1 MiB"),
    ],
    ids=["malformed", "invalid-utf8", "oversized"],
)
def test_compiled_validator_rejects_invalid_artifact_and_schema_json(
    tmp_path, target, content, diagnostic
):
    workspace, tests, artifact, schema, checks = compiled_fixture(tmp_path)
    write_checks(checks, artifact.name, str(schema))
    selected = artifact if target == "artifact" else schema
    selected.write_bytes(content)

    assert_rejected(run_validator(SCHEMA_VALIDATOR, str(checks), workspace), diagnostic)


def test_compiled_validator_rejects_non_object_schema(tmp_path):
    workspace, tests, artifact, schema, checks = compiled_fixture(tmp_path)
    schema.write_text("[]")
    write_checks(checks, artifact.name, str(schema))

    assert_rejected(
        run_validator(SCHEMA_VALIDATOR, str(checks), workspace),
        "schema must be an object or boolean",
    )


@pytest.mark.parametrize("target", ["artifact", "schema"])
@pytest.mark.parametrize("absolute", [False, True], ids=["relative", "absolute"])
def test_compiled_validator_rejects_path_escape(tmp_path, target, absolute):
    workspace, tests, artifact, schema, checks = compiled_fixture(tmp_path)
    outside = tmp_path / f"outside-{target}.json"
    outside.write_text(
        artifact.read_text() if target == "artifact" else schema.read_text()
    )
    artifact_value = (
        str(outside) if absolute and target == "artifact" else artifact.name
    )
    schema_value = str(outside) if absolute and target == "schema" else str(schema)
    if not absolute and target == "artifact":
        artifact_value = "../outside-artifact.json"
    if not absolute and target == "schema":
        schema_value = f"schemas/../../outside-{target}.json"
    write_checks(checks, artifact_value, schema_value)

    assert_rejected(run_validator(SCHEMA_VALIDATOR, str(checks), workspace), "escapes")


@pytest.mark.parametrize("target", ["artifact", "schema"])
def test_compiled_validator_rejects_symlink_escape(tmp_path, target):
    workspace, tests, artifact, schema, checks = compiled_fixture(tmp_path)
    outside = tmp_path / f"outside-{target}.json"
    outside.write_text(
        artifact.read_text() if target == "artifact" else schema.read_text()
    )
    selected = artifact if target == "artifact" else schema
    selected.unlink()
    selected.symlink_to(outside)
    write_checks(checks, artifact.name, str(schema))

    assert_rejected(run_validator(SCHEMA_VALIDATOR, str(checks), workspace), "escapes")


def test_compiled_validator_rejects_checks_traversal(tmp_path):
    workspace, tests, artifact, schema, checks = compiled_fixture(tmp_path)
    outside = tmp_path / CHECKS_FILENAME
    write_checks(outside, str(artifact), str(schema))

    assert_rejected(
        run_validator(SCHEMA_VALIDATOR, f"../{CHECKS_FILENAME}", workspace),
        "escapes",
    )


@pytest.mark.parametrize("target", ["checks", "artifact", "schema"])
def test_compiled_validator_handles_missing_files_and_directories(tmp_path, target):
    workspace, tests, artifact, schema, checks = compiled_fixture(tmp_path)
    write_checks(checks, artifact.name, str(schema))
    selected = {"checks": checks, "artifact": artifact, "schema": schema}[target]
    selected.unlink()
    assert_rejected(run_validator(SCHEMA_VALIDATOR, str(checks), workspace))
    selected.mkdir()

    assert_rejected(run_validator(SCHEMA_VALIDATOR, str(checks), workspace))
