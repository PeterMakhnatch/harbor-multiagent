"""Render user-facing options schemas for CLI inspection."""

import json
from collections.abc import Iterator
from typing import Any

from rich.console import Console
from rich.markup import escape
from rich.table import Table

console = Console()
_MAX_SCHEMA_DEPTH = 32
_MAX_SCHEMA_NODES = 1024


def validate_cli_name(name: str, kind: str) -> None:
    if not name.strip() or any(ord(char) < 32 or ord(char) == 127 for char in name):
        console.print(
            f"[red]Error:[/red] {kind} name must not be blank or contain control characters."
        )
        raise SystemExit(1)


def _schema_object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value


def _schema_array(value: Any, label: str) -> list[Any]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"{label} must be a non-empty array")
    return value


def _schema_json(value: Any) -> str:
    try:
        return json.dumps(value)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("Invalid schema value") from exc


def _visit_schema(visits: Iterator[int]) -> None:
    if next(visits, None) is None:
        raise ValueError("Options schema is too large")


def _schema_type(prop: dict[str, Any], visits: Iterator[int], depth: int = 0) -> str:
    _visit_schema(visits)
    if depth >= _MAX_SCHEMA_DEPTH:
        raise ValueError("Options schema is nested too deeply")
    if "anyOf" in prop:
        return " | ".join(
            _schema_type(_schema_object(item, "anyOf variant"), visits, depth + 1)
            for item in _schema_array(prop["anyOf"], "anyOf")
        )
    if "enum" in prop:
        return " | ".join(
            _schema_json(value) for value in _schema_array(prop["enum"], "enum")
        )
    if "const" in prop:
        return _schema_json(prop["const"])
    if "$ref" in prop:
        ref = prop["$ref"]
        if not isinstance(ref, str):
            raise ValueError("$ref must be a string")
        return str(ref).rsplit("/", 1)[-1]
    if "type" in prop:
        value = prop["type"]
        if not isinstance(value, str) and not (
            isinstance(value, list) and all(isinstance(item, str) for item in value)
        ):
            raise ValueError("type must be a string or array of strings")
        return str(value)
    return "any"


def _schema_default(name: str, prop: dict[str, Any], required: set[str]) -> str:
    if "default" in prop:
        return _schema_json(prop["default"])
    if name in required:
        return "required"
    return "—"


def print_options_table(name: str, schema: dict[str, Any]) -> None:
    schema = _schema_object(schema, "Options schema")
    definitions = _schema_object(schema.get("$defs", {}), "$defs")
    _print_options_table(
        name, schema, definitions, frozenset(), iter(range(_MAX_SCHEMA_NODES))
    )


def _print_options_table(
    name: str,
    schema: dict[str, Any],
    definitions: dict[str, Any],
    active_refs: frozenset[str],
    visits: Iterator[int],
) -> None:
    _visit_schema(visits)
    if len(active_refs) >= _MAX_SCHEMA_DEPTH:
        raise ValueError("Options schema is nested too deeply")
    if "$defs" in schema:
        _schema_object(schema["$defs"], "$defs")
    if "oneOf" in schema:
        for variant in _schema_array(schema["oneOf"], "oneOf"):
            ref = _schema_object(variant, "oneOf variant").get("$ref")
            if not isinstance(ref, str) or not ref.startswith("#/$defs/"):
                raise ValueError("oneOf variant must reference a schema definition")
            definition = ref.removeprefix("#/$defs/")
            if not definition or "/" in definition:
                raise ValueError("Invalid schema definition reference")
            definition = definition.replace("~1", "/").replace("~0", "~")
            if definition in active_refs:
                raise ValueError(f"Circular schema definition reference: {ref}")
            if definition not in definitions:
                raise ValueError(f"Missing schema definition: {ref}")
            target = _schema_object(definitions[definition], "Schema definition")
            _print_options_table(
                f"{name} ({definition})",
                target,
                definitions,
                active_refs | {definition},
                visits,
            )
        return
    properties = _schema_object(schema.get("properties", {}), "properties")
    required_names = schema.get("required", [])
    if not isinstance(required_names, list) or not all(
        isinstance(item, str) for item in required_names
    ):
        raise ValueError("required must be an array of strings")
    required = set(required_names)
    table = Table(title=escape(f"{name} options"), show_lines=False)
    table.add_column("Name", style="cyan")
    table.add_column("Type")
    table.add_column("Default")
    table.add_column("Description")
    for property_name, value in properties.items():
        if not isinstance(property_name, str):
            raise ValueError("Property name must be a string")
        if isinstance(value, bool):
            continue
        prop = _schema_object(value, "Property schema")
        description = prop.get("description", "")
        if not isinstance(description, str):
            raise ValueError("Property description must be a string")
        table.add_row(
            escape(property_name),
            escape(_schema_type(prop, visits)),
            escape(_schema_default(property_name, prop, required)),
            escape(description),
        )
    console.print(table)
