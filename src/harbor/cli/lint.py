import errno
import json
import os
import stat
import tomllib
from pathlib import Path
from typing import Annotated, Any

import typer
from pydantic import ValidationError

from harbor.lint.compose import ComposeLoadError
from harbor.lint.config import (
    MAX_LINT_CONFIG_BYTES,
    ConfigTooLargeError,
    read_lint_toml,
)
from harbor.lint.models import DEFAULT_RULES, LintConfig, LintRule, sort_findings
from harbor.models.dataset.paths import DatasetPaths
from harbor.models.task.paths import TaskPaths


def _lint_config(data: Any, source: str) -> LintConfig:
    try:
        return LintConfig.model_validate(data)
    except ValidationError:
        raise typer.BadParameter(
            f"Invalid lint configuration in {source}; use select, extend-select, "
            "and ignore arrays of known rule names. ALL is allowed for select "
            "and extend-select."
        ) from None


def _is_missing_or_loop(exc: OSError) -> bool:
    winerror: int | None = getattr(exc, "winerror", None)
    return exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP) or winerror == 1921


def _contained_config_path(path: Path) -> Path | None:
    try:
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(path.parent):
            return None
        if stat.S_ISREG(resolved.stat().st_mode):
            return resolved
    except RuntimeError:
        pass
    except OSError as exc:
        if not _is_missing_or_loop(exc):
            raise
    return None


def _read_lint_config(
    path: Path, *, task: bool = False, resolved_path: Path | None = None
) -> LintConfig:
    try:
        if resolved_path is None:
            resolved_path = _contained_config_path(path)
        if resolved_path is None:
            return LintConfig()
        data = read_lint_toml(resolved_path)
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        if task:
            return LintConfig()
        raise typer.BadParameter(f"Malformed TOML in {path}.") from None
    except ConfigTooLargeError:
        if task:
            return LintConfig()
        raise typer.BadParameter(
            f"Lint configuration in {path} exceeds {MAX_LINT_CONFIG_BYTES} bytes."
        ) from None
    except OSError:
        if task:
            return LintConfig()
        raise
    for key in ("metadata", "harbor", "lint"):
        if not isinstance(data, dict):
            raise typer.BadParameter(
                f"Invalid lint configuration in {path}; metadata.harbor.lint must be a table."
            )
        data = data.get(key, {})
    return _lint_config(data, str(path))


def _selected_rules(root: Path, cli_config: LintConfig) -> set[LintRule]:
    selected = set(DEFAULT_RULES)
    for parent in root.parents:
        manifest = parent / DatasetPaths.MANIFEST_FILENAME
        resolved_manifest = _contained_config_path(manifest)
        if resolved_manifest is not None:
            selected = _read_lint_config(
                manifest, resolved_path=resolved_manifest
            ).apply(selected)
            break
    selected = _read_lint_config(root / TaskPaths.CONFIG_FILENAME, task=True).apply(
        selected
    )
    return cli_config.apply(selected)


def _task_root(path: Path) -> Path:
    try:
        root = path.resolve(strict=True)
        if stat.S_ISDIR(root.stat().st_mode):
            return root
    except (RuntimeError, ValueError):
        pass
    except OSError as exc:
        if not _is_missing_or_loop(exc):
            raise
    raise typer.BadParameter("Every TASK_DIR must be an existing directory.") from None


def lint_command(
    task_dirs: Annotated[
        list[Path],
        typer.Argument(
            metavar="TASK_DIR...", help="Explicit task directories to lint."
        ),
    ],
    ignore: Annotated[
        list[str] | None,
        typer.Option("--ignore", help="Ignore an exact rule name; repeatable."),
    ] = None,
    select: Annotated[
        list[str] | None,
        typer.Option(
            "--select",
            help="Select an exact rule name or ALL instead of the defaults; repeatable.",
        ),
    ] = None,
    extend_select: Annotated[
        list[str] | None,
        typer.Option(
            "--extend-select",
            help="Add an exact rule name or ALL to the selected rules; repeatable.",
        ),
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit a JSON array of findings.")
    ] = False,
) -> None:
    from harbor.lint import lint_task

    if not task_dirs:
        raise typer.BadParameter("At least one TASK_DIR is required.")

    cli_config = _lint_config(
        {
            "select": select,
            "extend-select": extend_select or [],
            "ignore": ignore or [],
        },
        "CLI options",
    )
    try:
        roots = list(dict.fromkeys(_task_root(path) for path in task_dirs))
        findings = []
        for root in roots:
            selected = _selected_rules(root, cli_config)
            findings.extend(lint_task(root, selected_rules=selected))
        findings = sort_findings(findings)
        if json_output:
            output = json.dumps(
                [finding.model_dump() for finding in findings], indent=2
            )
        else:
            lines = []
            for finding in findings:
                try:
                    location = os.path.relpath(finding.path)
                except ValueError:
                    location = str(finding.path)
                if finding.line is not None:
                    location += f":{finding.line}"
                    if finding.column is not None:
                        location += f":{finding.column}"
                lines.append(f"{location} [{finding.rule}] {finding.message}")
            output = "\n".join(lines)
    except typer.BadParameter:
        raise
    except ComposeLoadError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from None
    except Exception as exc:
        # Never render exception text: validators and parsers can include secrets.
        typer.echo(
            f"Lint failed ({type(exc).__name__}); check task files and permissions.",
            err=True,
        )
        raise typer.Exit(2) from None
    if output:
        typer.echo(output)
    raise typer.Exit(1 if findings else 0)


LINT_HELP = "Statically check task files. Available rules: " + ", ".join(LintRule) + "."
