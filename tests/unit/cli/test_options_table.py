from io import StringIO

import pytest
from rich.console import Console

from harbor.cli import options

pytestmark = pytest.mark.unit


@pytest.fixture
def output(monkeypatch) -> StringIO:
    stream = StringIO()
    monkeypatch.setattr(options, "console", Console(file=stream, width=200))
    return stream


def test_options_table_renders_literal_markup(output: StringIO) -> None:
    name = "[red]agent[/red]"
    property_name = "[bold]key[/bold]"
    schema_type = "[italic]type[/italic]"
    default = "[green]default[/green]"
    description = "[blue]description[/blue]"
    options.print_options_table(
        name,
        {
            "properties": {
                "unconstrained": True,
                "forbidden": False,
                property_name: {
                    "type": schema_type,
                    "default": default,
                    "description": description,
                },
            }
        },
    )

    text = output.getvalue()
    for literal in (
        f"{name} options",
        property_name,
        schema_type,
        f'"{default}"',
        description,
    ):
        assert literal in text


@pytest.mark.parametrize("name", ["", " \u2003 ", "a\x00b", "a\nb", "a\x1bb", "a\x7fb"])
def test_validate_cli_name_rejects_blank_and_controls(
    name: str, output: StringIO
) -> None:
    with pytest.raises(SystemExit) as exc:
        options.validate_cli_name(name, "Agent")
    assert exc.value.code == 1
    assert (
        "Agent name must not be blank or contain control characters"
        in output.getvalue()
    )


def test_validate_cli_name_accepts_import_path() -> None:
    options.validate_cli_name("module.path:ClassName", "Environment")


@pytest.mark.parametrize(
    "schema",
    [
        None,
        [],
        {"$defs": []},
        {"$defs": None},
        {"oneOf": None},
        {"oneOf": {}},
        {"oneOf": []},
        {"oneOf": [None]},
        {"oneOf": [{}]},
        {"oneOf": [{"$ref": 2}]},
        {"oneOf": [{"$ref": "#/$defs/"}]},
        {"oneOf": [{"$ref": "#/properties/A"}], "$defs": {"A": {}}},
        {"oneOf": [{"$ref": "#/$defs/Missing"}]},
        {"oneOf": [{"$ref": "#/$defs/A"}], "$defs": {"A": None}},
        {"properties": []},
        {"properties": {"a": None}},
        {"properties": {"a": {"description": []}}},
        {"properties": {"a": {"anyOf": [None]}}},
        {"properties": {"a": {"anyOf": "string"}}},
        {"properties": {"a": {"enum": 1}}},
        {"properties": {"a": {"type": {}}}},
        {"required": [{}]},
    ],
)
def test_options_table_rejects_malformed_schema(schema) -> None:
    with pytest.raises(ValueError):
        options.print_options_table("agent", schema)


def test_options_table_rejects_circular_definition_reference() -> None:
    schema = {
        "oneOf": [{"$ref": "#/$defs/A"}],
        "$defs": {
            "A": {"oneOf": [{"$ref": "#/$defs/B"}]},
            "B": {"oneOf": [{"$ref": "#/$defs/A"}]},
        },
    }
    with pytest.raises(ValueError, match="Circular schema definition reference"):
        options.print_options_table("agent", schema)


def test_options_table_rejects_deep_definition_chain() -> None:
    definitions = {
        str(i): {"oneOf": [{"$ref": f"#/$defs/{i + 1}"}]} for i in range(100)
    }
    definitions["100"] = {"properties": {}}
    schema = {"oneOf": [{"$ref": "#/$defs/0"}], "$defs": definitions}
    with pytest.raises(ValueError, match="nested too deeply"):
        options.print_options_table("agent", schema)


def test_options_table_rejects_cyclic_anyof() -> None:
    prop = {}
    prop["anyOf"] = [prop]
    with pytest.raises(ValueError, match="nested too deeply"):
        options.print_options_table("agent", {"properties": {"field": prop}})


def test_options_table_bounds_shared_definition_expansion(monkeypatch) -> None:
    monkeypatch.setattr(options.console, "print", lambda _: None)
    definitions = {
        str(i): {"oneOf": [{"$ref": f"#/$defs/{i + 1}"}] * 2} for i in range(20)
    }
    definitions["20"] = {"properties": {}}
    schema = {"oneOf": [{"$ref": "#/$defs/0"}], "$defs": definitions}
    with pytest.raises(ValueError, match="schema is too large"):
        options.print_options_table("agent", schema)


def test_options_table_resolves_nested_refs_from_root_defs(output: StringIO) -> None:
    schema = {
        "oneOf": [{"$ref": "#/$defs/First"}, {"$ref": "#/$defs/Second"}],
        "$defs": {
            "First": {"oneOf": [{"$ref": "#/$defs/[blue]Shared"}]},
            "Second": {"oneOf": [{"$ref": "#/$defs/[blue]Shared"}]},
            "[blue]Shared": {
                "properties": {
                    "needed": {"type": "boolean"},
                    "optional": {
                        "anyOf": [{"type": "string"}, {"type": "null"}],
                        "default": None,
                    },
                },
                "required": ["needed"],
            },
        },
    }

    options.print_options_table("agent", schema)
    text = output.getvalue()
    assert "agent (First) ([blue]Shared) options" in text
    assert "agent (Second) ([blue]Shared) options" in text
    assert text.count("boolean") == 2
    assert text.count("required") == 2
    assert text.count("string | null") == 2
