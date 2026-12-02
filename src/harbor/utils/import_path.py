from __future__ import annotations

import importlib
import unicodedata
from typing import Any

IMPORT_PATH_FORMAT = "module.path:ClassName"


def import_symbol(import_path: str) -> Any:
    if import_path.count(":") != 1 or any(
        character.isspace() or unicodedata.category(character) == "Cc"
        for character in import_path
    ):
        raise ValueError(f"Import path must be in format '{IMPORT_PATH_FORMAT}'")

    module_path, symbol_name = import_path.split(":")
    if (
        not module_path
        or not symbol_name
        or not all(segment.isidentifier() for segment in module_path.split("."))
        or not symbol_name.isidentifier()
    ):
        raise ValueError(f"Import path must be in format '{IMPORT_PATH_FORMAT}'")

    try:
        module = importlib.import_module(module_path)
    except ImportError as exc:
        raise ValueError(f"Failed to import module '{module_path}': {exc}") from exc

    try:
        return getattr(module, symbol_name)
    except AttributeError as exc:
        raise ValueError(
            f"Module '{module_path}' has no class '{symbol_name}'"
        ) from exc


def import_class(
    import_path: str,
    *,
    base: type | None = None,
    label: str = "symbol",
) -> type:
    symbol = import_symbol(import_path)
    if not isinstance(symbol, type):
        raise TypeError(f"Imported {label} '{import_path}' must be a class")
    if base is not None and not issubclass(symbol, base):
        raise TypeError(
            f"Imported {label} '{import_path}' must subclass {base.__name__}"
        )
    return symbol
