import traceback

import pytest

from harbor.cli.job_plugins import (
    PluginConfig,
    attach_job_plugin,
    attach_job_plugins,
    finalize_job_plugins,
)
from harbor.models.job.plugin import BaseJobPlugin


class AttachPlugin(BaseJobPlugin):
    def __init__(self):
        super().__init__()
        self.started_with = None

    async def on_job_start(self, job):
        self.started_with = job
        job.plugins.append(self)

    async def on_job_end(self, job_result):
        pass


class KwargPlugin(BaseJobPlugin):
    def __init__(self, *, flag: bool = False):
        super().__init__()
        self.flag = flag

    async def on_job_start(self, job):
        job.plugins.append(self)

    async def on_job_end(self, job_result):
        pass


class SecretErrorPlugin(KwargPlugin):
    def __init__(self, *, token: str, api_key: str):
        raise TypeError(f"Rejected credentials {token}: {api_key}")


class EndPlugin(BaseJobPlugin):
    def __init__(self):
        super().__init__()
        self.ended_with = None

    async def on_job_start(self, job):
        return None

    async def on_job_end(self, job_result):
        self.ended_with = job_result


class NotAPlugin:
    pass


@pytest.mark.asyncio
async def test_attach_job_plugin():
    job = type("Job", (), {"plugins": []})()

    plugin = await attach_job_plugin(
        job, "tests.unit.cli.test_job_plugins:AttachPlugin"
    )

    assert plugin.started_with is job
    assert job.plugins == [plugin]


@pytest.mark.asyncio
async def test_attach_job_plugin_passes_kwargs_to_constructor():
    job = type("Job", (), {"plugins": []})()

    plugin = await attach_job_plugin(
        job,
        "tests.unit.cli.test_job_plugins:KwargPlugin",
        kwargs={"flag": True},
    )

    assert plugin.flag is True
    assert job.plugins == [plugin]


@pytest.mark.asyncio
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
async def test_attach_job_plugin_rejects_invalid_import_path(import_path):
    job = type("Job", (), {"plugins": []})()

    with pytest.raises(ValueError, match="Plugin import path"):
        await attach_job_plugin(job, import_path)
    assert not job.plugins


@pytest.mark.asyncio
@pytest.mark.parametrize("class_name", ["KwargPlugin", "SecretErrorPlugin"])
async def test_attach_job_plugin_redacts_constructor_errors(class_name):
    job = type("Job", (), {"plugins": []})()
    import_path = f"tests.unit.cli.test_job_plugins:{class_name}"
    kwargs = {"token": "private-token", "api_key": "private-key"}

    with pytest.raises(ValueError, match="Failed to construct plugin") as exc:
        await attach_job_plugin(job, import_path, kwargs=kwargs)

    assert "['api_key', 'token']" in str(exc.value)
    traceback_text = "".join(traceback.format_exception(exc.value))
    assert "private-token" not in traceback_text
    assert "private-key" not in traceback_text
    assert not job.plugins


@pytest.mark.asyncio
async def test_attach_job_plugins_from_cli_configs():
    job = type("Job", (), {"plugins": []})()

    plugins = await attach_job_plugins(
        job,
        [
            PluginConfig(
                import_path="tests.unit.cli.test_job_plugins:KwargPlugin",
                kwargs={"flag": True},
            ),
            PluginConfig(
                import_path="tests.unit.cli.test_job_plugins:AttachPlugin",
            ),
        ],
    )

    assert len(plugins) == 2
    assert plugins[0].flag is True
    assert job.plugins == plugins


@pytest.mark.asyncio
async def test_attach_job_plugin_rejects_non_plugin():
    job = type("Job", (), {"plugins": []})()

    with pytest.raises(TypeError, match="JobPlugin"):
        await attach_job_plugin(job, "tests.unit.cli.test_job_plugins:NotAPlugin")


@pytest.mark.asyncio
async def test_finalize_job_plugins_calls_on_job_end():
    plugin = EndPlugin()
    job_result = object()

    await finalize_job_plugins([plugin], job_result)

    assert plugin.ended_with is job_result


def test_base_job_plugin_requires_on_job_end():
    class IncompletePlugin(BaseJobPlugin):
        async def on_job_start(self, job):
            pass

    with pytest.raises(TypeError):
        IncompletePlugin()


@pytest.mark.asyncio
async def test_finalize_job_plugins_continues_after_failure():
    class FailingPlugin(BaseJobPlugin):
        async def on_job_start(self, job):
            return None

        async def on_job_end(self, job_result):
            raise RuntimeError("boom")

    succeeding = EndPlugin()
    job_result = object()

    await finalize_job_plugins([FailingPlugin(), succeeding], job_result)

    assert succeeding.ended_with is job_result
