"""Validate the analysis result JSON written by the evaluator agent.

Runs inside the verifier with stdlib Python only. The expected criteria
are read from criteria.json (generated from the rubric at assembly time).
Prints one reason per line on failure; exit code 0 means valid.
"""

import json
import sys
from pathlib import Path

VALID_OUTCOMES = {"pass", "fail", "not_applicable"}
MAX_JSON_BYTES = 1024 * 1024


def load_json(path: Path, label: str):
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_JSON_BYTES + 1)
        if len(raw) > MAX_JSON_BYTES:
            raise ValueError(f"{label} exceeds 1 MiB: {path}")
        return json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid {label}: {path}: {error}") from error


def resolve_result(value: str) -> Path:
    root = Path.cwd().resolve()
    path = Path(value)
    path = (path if path.is_absolute() else root / path).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"result path escapes task workspace: {value}")
    return path


def main() -> int:
    try:
        result_path = resolve_result(sys.argv[1])
        criteria_path = Path(__file__).parent / "criteria.json"
        criteria_data = load_json(criteria_path, "criteria file")
        if not isinstance(criteria_data, list) or not all(
            isinstance(name, str) for name in criteria_data
        ):
            raise ValueError("criteria file must contain a JSON array of strings")
        criteria = set(criteria_data)
        data = load_json(result_path, "result file")
    except (IndexError, OSError, RuntimeError, ValueError) as error:
        print(f"validation error: {error}")
        return 1

    if not isinstance(data, dict):
        print("result must be a JSON object with 'summary' and 'checks'")
        return 1

    errors = []

    summary = data.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        errors.append("summary must be a non-empty string")

    checks = data.get("checks")
    if not isinstance(checks, dict):
        errors.append("checks must be a JSON object keyed by criterion name")
    else:
        for name in sorted(criteria - checks.keys()):
            errors.append(f"missing criterion: {name}")
        for name in sorted(checks.keys() - criteria):
            errors.append(f"unexpected criterion: {name}")
        for name in sorted(criteria & checks.keys()):
            check = checks[name]
            if not isinstance(check, dict):
                errors.append(f"{name}: value must be an object")
                continue
            outcome = check.get("outcome")
            if not isinstance(outcome, str) or outcome not in VALID_OUTCOMES:
                errors.append(
                    f"{name}: outcome must be one of {sorted(VALID_OUTCOMES)}"
                )
            explanation = check.get("explanation")
            if not isinstance(explanation, str) or not explanation.strip():
                errors.append(f"{name}: explanation must be a non-empty string")

    for error in errors:
        print(error)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
