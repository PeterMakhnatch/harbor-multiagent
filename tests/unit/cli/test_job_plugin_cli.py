import sys
import traceback
from unittest.mock import AsyncMock, MagicMock
from pathlib import Path

import pytest

from harbor.cli.job_plugins import PluginConfig


def _make_task_dir(tmp_path: Path) -> Path:
    task_dir = tmp_path / "task"
    (task_dir / "environment").mkdir(parents=True)
    (task_dir / "environment" / "Dockerfile").write_text("FROM alpine:3.19\n")
    (task_dir / "tests").mkdir()
    (task_dir / "tests" / "test.sh").write_text("#!/usr/bin/env sh\nexit 0\n")
    (task_dir / "task.toml").write_text('version = "1.0"\n')
    (task_dir / "instruction.md").write_text("Do the thing.\n")
    return task_dir


def _patch_job_run(tmp_path: Path, monkeypatch):
    captured_config = None
    job_instance = MagicMock()
    job_instance._task_configs = []
    job_instance.job_dir = tmp_path / "jobs" / "plugin-test"
    job_instance.run = AsyncMock(
        return_value=MagicMock(
            started_at=None,
            finished_at=None,
            stats=MagicMock(evals={}),
        )
    )

    async def fake_create(config):
        nonlocal captured_config
        captured_config = config
        job_instance.config = config
        return job_instance

    attach_job_plugins = AsyncMock(return_value=[])

    monkeypatch.setattr("harbor.job.Job.create", fake_create)
    monkeypatch.setattr(
        "harbor.environments.factory.EnvironmentFactory.run_preflight",
        lambda **_: None,
    )
    monkeypatch.setattr(
        "harbor.cli.jobs.show_registry_hint_if_first_run", lambda _: None
    )
    monkeypatch.setattr("harbor.cli.jobs.print_job_results_tables", lambda _: None)
    monkeypatch.setattr("harbor.cli.job_plugins.attach_job_plugins", attach_job_plugins)

    return lambda: captured_config, attach_job_plugins


@pytest.mark.unit
def test_start_sets_plugin_from_cli(tmp_path: Path, monkeypatch):
    from harbor.cli.jobs import start

    task_dir = _make_task_dir(tmp_path)
    get_config, attach_job_plugins = _patch_job_run(tmp_path, monkeypatch)

    start(
        path=task_dir,
        jobs_dir=tmp_path / "jobs",
        job_name="plugin-test",
        job_plugin=["my_plugin:Plugin"],
        plugin_kwargs=["flag=true", "name=eval"],
    )

    captured_config = get_config()
    assert captured_config is not None
    assert not hasattr(captured_config, "plugins")
    attach_job_plugins.assert_awaited_once()
    assert attach_job_plugins.await_args.args[1] == [
        PluginConfig(
            import_path="my_plugin:Plugin",
            kwargs={"flag": True, "name": "eval"},
        )
    ]


@pytest.mark.unit
def test_start_sets_multiple_plugins_from_cli(tmp_path: Path, monkeypatch):
    from harbor.cli.jobs import start

    task_dir = _make_task_dir(tmp_path)
    _, attach_job_plugins = _patch_job_run(tmp_path, monkeypatch)

    start(
        path=task_dir,
        jobs_dir=tmp_path / "jobs",
        job_name="plugin-test",
        job_plugin=["first:Plugin", "second:Plugin"],
    )

    attach_job_plugins.assert_awaited_once()
    assert attach_job_plugins.await_args.args[1] == [
        PluginConfig(import_path="first:Plugin"),
        PluginConfig(import_path="second:Plugin"),
    ]


@pytest.mark.unit
def test_start_ignores_plugins_in_config_file(tmp_path: Path, monkeypatch):
    from harbor.cli.jobs import start

    task_dir = _make_task_dir(tmp_path)
    get_config, attach_job_plugins = _patch_job_run(tmp_path, monkeypatch)
    config_path = tmp_path / "job.yaml"
    config_path.write_text("plugins:\n  - import_path: my_plugin:Plugin\n")

    with pytest.warns(DeprecationWarning, match="plugins"):
        start(
            config_path=[str(config_path)],
            path=task_dir,
            jobs_dir=tmp_path / "jobs",
            job_name="plugin-test",
        )

    captured_config = get_config()
    assert captured_config is not None
    assert not hasattr(captured_config, "plugins")
    attach_job_plugins.assert_awaited_once()
    assert attach_job_plugins.await_args.args[1] == []


@pytest.mark.unit
def test_start_sets_prefixed_plugin_kwargs_from_cli(tmp_path: Path, monkeypatch):
    from harbor.cli.jobs import start

    task_dir = _make_task_dir(tmp_path)
    _, attach_job_plugins = _patch_job_run(tmp_path, monkeypatch)

    start(
        path=task_dir,
        jobs_dir=tmp_path / "jobs",
        job_name="plugin-test",
        job_plugin=["first:Plugin", "second:Plugin"],
        plugin_kwargs=["first:Plugin.flag=true", "second:Plugin.name=eval"],
    )

    attach_job_plugins.assert_awaited_once()
    assert attach_job_plugins.await_args.args[1] == [
        PluginConfig(import_path="first:Plugin", kwargs={"flag": True}),
        PluginConfig(import_path="second:Plugin", kwargs={"name": "eval"}),
    ]


@pytest.mark.unit
class TestPluginConfigsFromCli:
    def _configs(self, plugins, kwargs):
        from harbor.cli.job_plugins import plugin_configs_from_cli

        return plugin_configs_from_cli(plugins, kwargs)

    def test_prefixed_kwargs_bind_to_matching_plugin(self):
        configs = self._configs(
            ["langsmith", "wandb"],
            ["langsmith.project=demo", "wandb.entity=team"],
        )
        assert configs == [
            PluginConfig(import_path="langsmith", kwargs={"project": "demo"}),
            PluginConfig(import_path="wandb", kwargs={"entity": "team"}),
        ]

    def test_import_path_prefix(self):
        configs = self._configs(
            ["pkg.mod:Cls", "other:Plugin"],
            ["pkg.mod:Cls.flag=true"],
        )
        assert configs == [
            PluginConfig(import_path="pkg.mod:Cls", kwargs={"flag": True}),
            PluginConfig(import_path="other:Plugin", kwargs={}),
        ]

    def test_longest_prefix_wins(self):
        configs = self._configs(["a", "a.b"], ["a.b.x=1"])
        assert configs == [
            PluginConfig(import_path="a", kwargs={}),
            PluginConfig(import_path="a.b", kwargs={"x": 1}),
        ]

    def test_single_plugin_mixes_prefixed_and_unprefixed(self):
        configs = self._configs(
            ["langsmith"],
            ["flag=true", "langsmith.name=eval"],
        )
        assert configs == [
            PluginConfig(
                import_path="langsmith", kwargs={"flag": True, "name": "eval"}
            ),
        ]

    def test_single_plugin_non_matching_dotted_key_stays_literal(self):
        configs = self._configs(["langsmith"], ["nested.key=1"])
        assert configs == [
            PluginConfig(import_path="langsmith", kwargs={"nested.key": 1}),
        ]

    def test_unmatched_prefix_with_multiple_plugins_raises(self):
        with pytest.raises(
            ValueError,
            match=r"Plugin kwargs require exactly one --plugin.*'unknown\.flag'",
        ):
            self._configs(["first:Plugin", "second:Plugin"], ["unknown.flag=true"])

    def test_empty_param_after_prefix_raises(self):
        with pytest.raises(ValueError, match=r"Invalid plugin kwarg: 'langsmith\.'"):
            self._configs(["langsmith", "wandb"], ["langsmith.=1"])

    def test_duplicate_plugin_values_share_bound_kwargs(self):
        configs = self._configs(
            ["langsmith", "langsmith"],
            ["langsmith.flag=true"],
        )
        assert configs == [
            PluginConfig(import_path="langsmith", kwargs={"flag": True}),
            PluginConfig(import_path="langsmith", kwargs={"flag": True}),
        ]
        assert configs[0].kwargs is not configs[1].kwargs

    def test_value_with_equals_sign(self):
        configs = self._configs(["langsmith", "wandb"], ["langsmith.k=a=b"])
        assert configs[0] == PluginConfig(import_path="langsmith", kwargs={"k": "a=b"})

    @pytest.mark.parametrize(
        "import_path",
        [
            "",
            "   ",
            "\u2000",
            "foo\x00bar",
            "foo\t",
            "foo\n",
            "foo\x1f",
            "foo\x7f",
            "foo\x80",
            "foo\x9f",
        ],
    )
    def test_invalid_import_paths(self, import_path):
        with pytest.raises(ValueError, match="Plugin import path"):
            self._configs([import_path], [])

    @pytest.mark.parametrize(
        "control", ["\x00", "\t", "\n", "\x1f", "\x7f", "\x80", "\x9f"]
    )
    @pytest.mark.parametrize("template", ["tok{}en=secret", "token=secret{}tail"])
    def test_plugin_kwargs_reject_controls(self, control, template):
        with pytest.raises(ValueError, match="Plugin kwargs.*control") as exc:
            self._configs(["langsmith"], [template.format(control)])

        assert "secret" not in str(exc.value)
        assert template.format(control) not in str(exc.value)

    @pytest.mark.parametrize(
        ("plugins", "kwarg", "message"),
        [
            (
                ["langsmith", "wandb"],
                "unknown.token=hidden",
                r"Offending kwarg: 'unknown\.token'",
            ),
            (
                ["langsmith", "wandb"],
                "langsmith.=hidden",
                r"Invalid plugin kwarg: 'langsmith\.'",
            ),
            (["langsmith"], "hidden", "Invalid kwarg format"),
            (["langsmith"], "langsmith.hidden", "Invalid plugin kwarg"),
            (["langsmith", "wandb"], "hidden", "Offending kwarg:"),
            ([], "token=hidden", "Offending kwarg: 'token'"),
        ],
    )
    def test_invalid_kwargs_redact_values(self, plugins, kwarg, message):
        with pytest.raises(ValueError, match=message) as exc:
            self._configs(plugins, [kwarg])

        assert "hidden" not in str(exc.value)

    def test_kwargs_parser_error_suppresses_exception_chain(self):
        limit = sys.get_int_max_str_digits()
        if limit == 0:
            pytest.skip("Python integer conversion limit is disabled")
        value = "9" * (limit + 1)

        with pytest.raises(ValueError, match="Invalid plugin kwargs") as exc:
            self._configs(["langsmith"], [f"token={value}"])

        assert value not in "".join(traceback.format_exception(exc.value))


@pytest.mark.unit
def test_start_rejects_plugin_kwargs_with_multiple_plugins():
    from harbor.cli.jobs import start

    with pytest.raises(ValueError, match="Plugin kwargs require exactly one --plugin"):
        start(
            job_plugin=["first:Plugin", "second:Plugin"],
            plugin_kwargs=["flag=true"],
        )


@pytest.mark.unit
def test_start_rejects_plugin_kwargs_without_plugin():
    from harbor.cli.jobs import start

    with pytest.raises(ValueError, match="Plugin kwargs require"):
        start(plugin_kwargs=["flag=true"])
