from importlib.metadata import EntryPoint

import pytest

from harbor.cli.plugin_registry import (
    list_plugin_entry_points,
    resolve_plugin_import_path,
)


@pytest.mark.parametrize(
    "import_path",
    [
        "my_plugin:Plugin",
        "my_package.my_plugin:Plugin",
        "_private._plugin:Plugin_",
        "paquete.módulo:Complemento",
    ],
)
def test_resolve_plugin_import_path_passthrough_module_class(import_path):
    assert resolve_plugin_import_path(import_path) == import_path


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("", "must not be empty"),
        (" ", "whitespace or control characters"),
        ("\t\n", "whitespace or control characters"),
        ("bad name", "whitespace or control characters"),
        ("bad\tname", "whitespace or control characters"),
        ("bad\x00name", "whitespace or control characters"),
        ("my_plugin :Plugin", "whitespace or control characters"),
        ("my_plugin:Bad Plugin", "whitespace or control characters"),
        ("my_plugin:Bad\x1fPlugin", "whitespace or control characters"),
    ],
)
def test_resolve_plugin_import_path_rejects_blank_whitespace_and_control_names(
    name, message, monkeypatch
):
    def fail_on_lookup(*, group):
        raise AssertionError("Registry lookup must not occur for invalid input")

    monkeypatch.setattr("harbor.cli.plugin_registry.entry_points", fail_on_lookup)

    with pytest.raises(ValueError, match=message):
        resolve_plugin_import_path(name)


@pytest.mark.parametrize(
    ("import_path", "message"),
    [
        ("a:b:c", "exactly one colon"),
        ("mod:sub:Cls", "exactly one colon"),
        (":", "non-empty dotted Python module path"),
        ("mod:", "class name must be a non-empty Python identifier"),
        (":Cls", "non-empty dotted Python module path"),
        ("mod..sub:Cls", "non-empty dotted Python module path"),
        (".mod:Cls", "non-empty dotted Python module path"),
        ("mod.:Cls", "non-empty dotted Python module path"),
        ("1mod:Cls", "non-empty dotted Python module path"),
        ("mod.sub-name:Cls", "non-empty dotted Python module path"),
        ("mod:123Cls", "class name must be a non-empty Python identifier"),
        ("mod:bad-class", "class name must be a non-empty Python identifier"),
        ("mod:Nested.Cls", "class name must be a non-empty Python identifier"),
    ],
)
def test_resolve_plugin_import_path_rejects_malformed_import_paths(
    import_path, message, monkeypatch
):
    def fail_on_lookup(*, group):
        raise AssertionError("Registry lookup must not occur for invalid input")

    monkeypatch.setattr("harbor.cli.plugin_registry.entry_points", fail_on_lookup)

    with pytest.raises(ValueError, match=message):
        resolve_plugin_import_path(import_path)


def test_resolve_plugin_import_path_uses_entry_point(monkeypatch):
    entry_point = EntryPoint(
        name="langsmith",
        value="harbor_langsmith:LangSmithPlugin",
        group="harbor.plugins",
    )
    monkeypatch.setattr(
        "harbor.cli.plugin_registry.entry_points",
        lambda *, group: [entry_point] if group == "harbor.plugins" else [],
    )

    assert resolve_plugin_import_path("langsmith") == "harbor_langsmith:LangSmithPlugin"


def test_resolve_plugin_import_path_unknown_plugin(monkeypatch):
    monkeypatch.setattr(
        "harbor.cli.plugin_registry.entry_points",
        lambda *, group: [],
    )

    with pytest.raises(ValueError, match="Unknown plugin 'missing'"):
        resolve_plugin_import_path("missing")


def test_list_plugin_entry_points(monkeypatch):
    entry_points = [
        EntryPoint(
            name="b",
            value="pkg_b:PluginB",
            group="harbor.plugins",
        ),
        EntryPoint(
            name="a",
            value="pkg_a:PluginA",
            group="harbor.plugins",
        ),
    ]
    monkeypatch.setattr(
        "harbor.cli.plugin_registry.entry_points",
        lambda *, group: entry_points if group == "harbor.plugins" else [],
    )

    assert list_plugin_entry_points() == {
        "b": "pkg_b:PluginB",
        "a": "pkg_a:PluginA",
    }
