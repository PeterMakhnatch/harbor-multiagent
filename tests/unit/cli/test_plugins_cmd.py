from io import StringIO

from rich.console import Console

from harbor.cli import plugins_cmd


def test_list_plugins_renders_entry_points_literally(monkeypatch):
    name = "[bold]my-plugin[/bold]"
    import_path = "[red]my_plugin:Plugin[/red]"
    output = StringIO()
    monkeypatch.setattr(plugins_cmd, "console", Console(file=output, width=120))
    monkeypatch.setattr(
        plugins_cmd, "list_plugin_entry_points", lambda: {name: import_path}
    )

    plugins_cmd.list_plugins()

    assert name in output.getvalue()
    assert import_path in output.getvalue()


def test_list_plugins_renders_empty_group_literally(monkeypatch):
    group = "[red]harbor.plugins[/red]"
    output = StringIO()
    monkeypatch.setattr(plugins_cmd, "console", Console(file=output, width=120))
    monkeypatch.setattr(plugins_cmd, "list_plugin_entry_points", lambda: {})
    monkeypatch.setattr(plugins_cmd, "PLUGIN_ENTRY_POINT_GROUP", group)

    plugins_cmd.list_plugins()

    assert group in output.getvalue()
