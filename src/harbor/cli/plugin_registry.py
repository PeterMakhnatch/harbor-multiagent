import unicodedata
from importlib.metadata import entry_points

PLUGIN_ENTRY_POINT_GROUP = "harbor.plugins"


def _validate_plugin_name(name: str) -> None:
    if not name:
        raise ValueError("Plugin name must not be empty.")
    if any(
        character.isspace() or unicodedata.category(character) == "Cc"
        for character in name
    ):
        raise ValueError(
            "Plugin name must not contain whitespace or control characters."
        )


def list_plugin_entry_points() -> dict[str, str]:
    return {
        entry_point.name: entry_point.value
        for entry_point in entry_points(group=PLUGIN_ENTRY_POINT_GROUP)
    }


def resolve_plugin_import_path(name: str) -> str:
    _validate_plugin_name(name)

    if ":" in name:
        if name.count(":") != 1:
            raise ValueError("Plugin import path must contain exactly one colon.")
        module_name, class_name = name.split(":")
        if not module_name or any(
            not component.isidentifier() for component in module_name.split(".")
        ):
            raise ValueError(
                "Plugin import path must contain a non-empty dotted Python module path."
            )
        if not class_name.isidentifier():
            raise ValueError("Plugin class name must be a non-empty Python identifier.")
        return name

    registered = list_plugin_entry_points()
    import_path = registered.get(name)
    if import_path is None:
        available = ", ".join(sorted(registered)) or "(none installed)"
        raise ValueError(
            f"Unknown plugin {name!r}. Installed plugins: {available}. "
            f"Run `harbor plugins list` or pass a module:Class import path."
        )
    return import_path
