"""Validate compiled task artifacts against JSON schemas."""

import importlib
import json
import sys
from pathlib import Path
from typing import Any

MAX_JSON_BYTES = 1024 * 1024

jsonschema_module: Any = None
JsonSchemaErrors: Any = ()

try:
    jsonschema_module = importlib.import_module("jsonschema")
    jsonschema_exceptions = importlib.import_module("jsonschema.exceptions")
    JsonSchemaErrors = (
        jsonschema_exceptions.ValidationError,
        jsonschema_exceptions.SchemaError,
    )
except ImportError:
    pass


def load_json(path: Path, label: str) -> Any:
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_JSON_BYTES + 1)
        if len(raw) > MAX_JSON_BYTES:
            raise ValueError(f"{label} exceeds 1 MiB: {path}")
        return json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid {label}: {path}: {error}") from error


def resolve_path(value: str, root: Path, label: str) -> Path:
    path = Path(value)
    path = (path if path.is_absolute() else root / path).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"{label} escapes allowed root: {value}")
    return path


def main() -> int:
    try:
        workspace = Path.cwd().resolve()
        checks_argument = Path(sys.argv[1])
        if checks_argument.is_absolute():
            checks_path = checks_argument.resolve()
            if checks_path.name != "artifact-schema-checks.json":
                raise ValueError("checks file must be artifact-schema-checks.json")
        else:
            checks_path = resolve_path(checks_argument, workspace, "checks file")
        checks = load_json(checks_path, "checks file")
    except (IndexError, OSError, RuntimeError, ValueError) as error:
        print(f"validation error: {error}")
        return 1

    errors: list[str] = []
    if jsonschema_module is None:
        print("jsonschema is required for artifact schema validation")
        return 1
    if not isinstance(checks, list):
        print("checks file must contain a JSON array")
        return 1

    for index, check in enumerate(checks):
        if not isinstance(check, dict) or not all(
            isinstance(check.get(key), str) and check[key]
            for key in ("artifact_path", "schema_path")
        ):
            errors.append(
                f"check {index} must contain artifact_path and schema_path strings"
            )
            continue

        try:
            artifact_path = resolve_path(
                check["artifact_path"], workspace, "artifact path"
            )
            artifact = load_json(artifact_path, "artifact")
        except (OSError, RuntimeError, ValueError) as error:
            errors.append(str(error))
            continue

        try:
            schema_path = resolve_path(
                check["schema_path"], checks_path.parent, "schema path"
            )
            schema = load_json(schema_path, "schema")
            if not isinstance(schema, (dict, bool)):
                raise ValueError(f"schema must be an object or boolean: {schema_path}")
            jsonschema_module.validate(artifact, schema)
        except (OSError, RuntimeError, ValueError) as error:
            errors.append(str(error))
        except JsonSchemaErrors as error:
            errors.append(f"schema validation failed for {artifact_path}: {error}")

    for error in errors:
        print(error)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
