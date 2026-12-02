from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from harbor.models.job.plugin import JobPlugin
from harbor.models.job.result import JobResult
from harbor.cli.plugin_registry import resolve_plugin_import_path
from harbor.cli.utils import parse_kwargs
from harbor.utils.import_path import import_class

if TYPE_CHECKING:
    from harbor.job import Job

logger = logging.getLogger(__name__)
_CONTROL_CHARACTER = re.compile(r"[\x00-\x1f\x7f-\x9f]")


class PluginConfig(BaseModel):
    import_path: str
    kwargs: dict[str, Any] = Field(default_factory=dict)


def _validate_import_path(import_path: str) -> None:
    if not import_path.strip() or _CONTROL_CHARACTER.search(import_path):
        raise ValueError(
            "Plugin import path must not be blank or contain control characters."
        )


def plugin_configs_from_cli(
    job_plugin: list[str] | None,
    plugin_kwargs: list[str] | None,
) -> list[PluginConfig]:
    """Build plugin configs from repeated ``--plugin`` / ``--plugin-kwarg`` flags."""
    plugin_import_paths = job_plugin or []
    for import_path in plugin_import_paths:
        _validate_import_path(import_path)
    kwargs_by_plugin: dict[str, list[str]] = {p: [] for p in plugin_import_paths}
    for kwarg in plugin_kwargs or []:
        if _CONTROL_CHARACTER.search(kwarg):
            raise ValueError("Plugin kwargs must not contain control characters.")
        key_part, sep, value_part = kwarg.partition("=")
        key = key_part.strip()
        matches = [p for p in plugin_import_paths if key.startswith(f"{p}.")]
        if matches:
            plugin = max(matches, key=len)
            param = key[len(plugin) + 1 :]
            if not sep or not param:
                invalid_key = key if sep else "<missing separator>"
                raise ValueError(
                    f"Invalid plugin kwarg: {invalid_key!r}. Expected [PLUGIN.]key=value."
                )
            kwargs_by_plugin[plugin].append(f"{param}={value_part}")
        elif len(plugin_import_paths) == 1:
            if not sep:
                raise ValueError("Invalid kwarg format. Expected key=value.")
            kwargs_by_plugin[plugin_import_paths[0]].append(kwarg)
        else:
            invalid_key = key if sep else "<missing separator>"
            raise ValueError(
                "Plugin kwargs require exactly one --plugin unless the key has a "
                f"'PLUGIN.' prefix that matches a --plugin value. "
                f"Offending kwarg: {invalid_key!r}."
            )
    try:
        return [
            PluginConfig(import_path=p, kwargs=parse_kwargs(kwargs_by_plugin[p]))
            for p in plugin_import_paths
        ]
    except ValueError:
        raise ValueError("Invalid plugin kwargs.") from None


async def attach_job_plugin(
    job: Job,
    import_path: str,
    *,
    kwargs: dict[str, Any] | None = None,
) -> JobPlugin:
    _validate_import_path(import_path)
    resolved_import_path = resolve_plugin_import_path(import_path)
    plugin_cls = import_class(resolved_import_path, label="plugin")
    try:
        plugin = plugin_cls(**(kwargs or {}))
    except TypeError:
        raise ValueError(
            f"Failed to construct plugin {import_path!r} with kwarg keys "
            f"{sorted(kwargs or {})}"
        ) from None
    if not isinstance(plugin, JobPlugin):
        raise TypeError(f"{import_path!r} is not a JobPlugin.")
    await plugin.on_job_start(job)
    return plugin


async def attach_job_plugins(
    job: Job, plugin_configs: list[PluginConfig]
) -> list[JobPlugin]:
    plugins = []
    for plugin_config in plugin_configs:
        plugins.append(
            await attach_job_plugin(
                job,
                plugin_config.import_path,
                kwargs=plugin_config.kwargs,
            )
        )
    return plugins


async def finalize_job_plugins(plugins: list[JobPlugin], job_result: JobResult) -> None:
    for plugin in plugins:
        try:
            await plugin.on_job_end(job_result)
        except Exception:
            logger.warning(
                "Job plugin %s failed during on_job_end",
                type(plugin).__name__,
                exc_info=True,
            )
