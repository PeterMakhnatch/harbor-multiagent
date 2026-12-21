import pytest

import harbor.utils.import_path as import_path_module
from harbor.utils.import_path import import_class, import_symbol


class ExampleClass:
    pass


example_instance = object()


def test_import_symbol_loads_class():
    assert (
        import_symbol("tests.unit.utils.test_import_path:ExampleClass") is ExampleClass
    )


def test_import_symbol_requires_colon():
    with pytest.raises(ValueError, match="module.path:ClassName"):
        import_symbol("invalid.path")


@pytest.mark.parametrize(
    "import_path",
    [
        "",
        "module.path.Symbol",
        "module.path:Symbol:extra",
        "module::Symbol",
        ":Symbol",
        "module.path:",
        ":",
        ".module:Symbol",
        "module.:Symbol",
        "module..path:Symbol",
        "1module:Symbol",
        "module.1path:Symbol",
        "module-path:Symbol",
        "module:1Symbol",
        "module:Symbol-Name",
        " module.path:Symbol",
        "module .path:Symbol",
        "mod ule.path:Symbol",
        "module.path: Symbol",
        "module.path:Sym bol",
        "module.path:Symbol ",
        "module.\tpath:Symbol",
        "module.path:Symbol\n",
        "module.path:\u00a0Symbol",
        "module.\u2003path:Symbol",
        "module.\x00path:Symbol",
        "module.path:Symbol\x1f",
        "\x7fmodule.path:Symbol",
        "module.path:\u009fSymbol",
    ],
)
def test_import_symbol_rejects_invalid_syntax_before_import(import_path, monkeypatch):
    def fail_import(module_path):
        raise AssertionError(f"Unexpected import of {module_path!r}")

    monkeypatch.setattr(import_path_module.importlib, "import_module", fail_import)

    with pytest.raises(ValueError, match="module.path:ClassName"):
        import_symbol(import_path)


def test_import_symbol_loads_function():
    assert import_symbol("math:sqrt")(9) == 3


def test_import_symbol_raises_for_missing_module():
    with pytest.raises(ValueError, match="Failed to import module"):
        import_symbol("nonexistent.module:ExampleClass")


def test_import_symbol_raises_for_missing_symbol():
    with pytest.raises(ValueError, match="has no class"):
        import_symbol("tests.unit.utils.test_import_path:MissingClass")


def test_import_class_requires_type():
    with pytest.raises(TypeError, match="must be a class"):
        import_class(
            "tests.unit.utils.test_import_path:example_instance", label="plugin"
        )


def test_import_class_validates_base():
    with pytest.raises(TypeError, match="must subclass str"):
        import_class(
            "tests.unit.utils.test_import_path:ExampleClass",
            base=str,
            label="plugin",
        )
