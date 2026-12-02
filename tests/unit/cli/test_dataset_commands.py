import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import click
import pytest
from typer.main import get_command
from typer.testing import CliRunner

from harbor.api.client import HarborAPIError
from harbor.cli.datasets import datasets_app
from harbor.cli.main import app
from harbor.models.registry import DatasetSummary


def test_dataset_edit_commands_visibility() -> None:
    root = get_command(app)
    assert isinstance(root, click.Group)
    dataset = root.commands["dataset"]
    assert isinstance(dataset, click.Group)

    for name in ("add", "remove"):
        assert root.commands[name].hidden
        assert not dataset.commands[name].hidden


@pytest.mark.parametrize("prefix", [[], ["dataset"], ["datasets"]])
@pytest.mark.parametrize(
    "options", [[], ["--to", "target", "--scan"], ["-t", "target"]]
)
def test_add_command_routes_arguments(prefix: list[str], options: list[str]) -> None:
    with patch("harbor.cli.add._add_async", new_callable=AsyncMock) as add:
        result = CliRunner().invoke(
            app, [*prefix, "add", "org/task-a", "org/task-b", *options]
        )

    assert result.exit_code == 0, result.exception
    add.assert_awaited_once_with(
        ["org/task-a", "org/task-b"],
        Path("target") if options else Path("."),
        "--scan" in options,
    )


@pytest.mark.parametrize("prefix", [[], ["dataset"], ["datasets"]])
@pytest.mark.parametrize("options", [[], ["--from", "target", "--scan"]])
def test_remove_command_routes_arguments(prefix: list[str], options: list[str]) -> None:
    with patch("harbor.cli.remove._remove_async", new_callable=AsyncMock) as remove:
        result = CliRunner().invoke(app, [*prefix, "remove", "org/task", *options])

    assert result.exit_code == 0, result.exception
    remove.assert_awaited_once_with(
        "org/task", Path("target") if options else Path("."), "--scan" in options
    )


@pytest.mark.parametrize("command", ["dataset", "datasets"])
def test_list_datasets_defaults_to_package_registry(command: str) -> None:
    with (
        patch("harbor.registry.client.package.PackageDatasetClient") as package_client,
        patch("harbor.registry.client.factory.RegistryClientFactory.create") as factory,
    ):
        package_client.return_value.list_datasets = AsyncMock(
            return_value=[
                DatasetSummary(
                    name="acme/benchmark",
                    version="sha256:abc",
                    description="Benchmark",
                    task_count=3,
                )
            ]
        )

        result = CliRunner().invoke(app, [command, "list"])

    assert result.exit_code == 0, result.exception
    package_client.assert_called_once_with()
    package_client.return_value.list_datasets.assert_awaited_once_with()
    factory.assert_not_called()


@pytest.mark.parametrize(
    ("legacy", "registry_url", "registry_path", "repo"),
    [
        (True, None, None, None),
        (False, "https://example.com/registry.json", None, None),
        (False, None, Path("registry.json"), None),
        (False, None, None, "acme/registry"),
        (False, None, Path("datasets/registry.json"), "acme/registry"),
    ],
)
def test_list_datasets_routes_legacy_and_explicit_registries(
    legacy: bool,
    registry_url: str | None,
    registry_path: Path | None,
    repo: str | None,
) -> None:
    options = ["--legacy"] if legacy else []
    for flag, value in (
        ("--registry-url", registry_url),
        ("--registry-path", registry_path),
        ("--repo", repo),
    ):
        if value is not None:
            options.extend([flag, str(value)])

    with (
        patch("harbor.registry.client.package.PackageDatasetClient") as package_client,
        patch("harbor.registry.client.factory.RegistryClientFactory.create") as factory,
    ):
        factory.return_value.list_datasets = AsyncMock(return_value=[])

        result = CliRunner().invoke(app, ["datasets", "list", *options])

    assert result.exit_code == 0, result.exception
    package_client.assert_not_called()
    factory.assert_called_once_with(
        registry_url=registry_url, registry_path=registry_path, repo=repo
    )
    factory.return_value.list_datasets.assert_awaited_once_with()


@pytest.mark.parametrize("command", ["dataset", "datasets"])
@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("page", [None, 1, 2, 3])
def test_list_datasets_json_preserves_values_and_selects_pages(
    command: str, legacy: bool, page: int | None
) -> None:
    datasets = [
        DatasetSummary(
            name=f"acme/benchmark-{i}",
            version="sha256:" + str(i) * 64 if i else None,
            description="Benchmark [bold] with Unicode: \u00e9",
            task_count=i,
        )
        for i in range(5)
    ]
    options = ["--json", "--limit", "2"]
    if page is not None:
        options.extend(["--page", str(page)])
    if legacy:
        options.append("--legacy")
    client_path = (
        "harbor.registry.client.factory.RegistryClientFactory.create"
        if legacy
        else "harbor.registry.client.package.PackageDatasetClient"
    )
    with patch(client_path) as client:
        client.return_value.list_datasets = AsyncMock(return_value=datasets[::-1])
        result = CliRunner().invoke(app, [command, "list", *options])

    assert result.exit_code == 0, result.exception
    expected = datasets if page is None else datasets[(page - 1) * 2 : page * 2]
    assert json.loads(result.stdout) == [
        dataset.model_dump(mode="json") for dataset in expected
    ]


def test_list_datasets_json_empty_registry() -> None:
    with patch("harbor.registry.client.package.PackageDatasetClient") as client:
        client.return_value.list_datasets = AsyncMock(return_value=[])
        result = CliRunner().invoke(app, ["datasets", "list", "--json"])

    assert result.exit_code == 0, result.exception
    assert json.loads(result.stdout) == []


@pytest.mark.parametrize(
    "options", [["--page", "0"], ["--limit", "0"], ["--page", "-1"], ["--limit", "-1"]]
)
def test_list_datasets_rejects_nonpositive_pagination(options: list[str]) -> None:
    with patch("harbor.registry.client.package.PackageDatasetClient") as client:
        result = CliRunner().invoke(app, ["datasets", "list", *options])

    assert result.exit_code == 2
    client.assert_not_called()


def test_list_datasets_rejects_page_past_end() -> None:
    with patch("harbor.registry.client.package.PackageDatasetClient") as client:
        client.return_value.list_datasets = AsyncMock(return_value=[])
        result = CliRunner().invoke(app, ["datasets", "list", "--json", "--page", "2"])

    assert result.exit_code == 2


@pytest.mark.parametrize("command", ["list", "download"])
@pytest.mark.parametrize("option", ["--repo", "--registry-url"])
@pytest.mark.parametrize("value", ["", " ", "a\x00b", "a\nb", "a\x7fb", "a\x85b"])
def test_dataset_registry_options_reject_invalid_text(
    command: str, option: str, value: str
) -> None:
    args = [command]
    if command == "download":
        args.append("demo")
    with (
        patch("harbor.registry.client.factory.RegistryClientFactory.create") as factory,
        patch("harbor.cli.download._download_dataset", new_callable=AsyncMock) as fetch,
    ):
        result = CliRunner().invoke(datasets_app, [*args, option, value])

    assert result.exit_code == 2
    factory.assert_not_called()
    fetch.assert_not_called()


@pytest.mark.parametrize(
    "dataset", ["", " ", "@v1", "demo@", "demo@ ", " @v1", "d\x00emo", "demo@v\x9f1"]
)
def test_download_rejects_invalid_dataset_reference(dataset: str) -> None:
    with patch(
        "harbor.cli.download._download_dataset", new_callable=AsyncMock
    ) as fetch:
        result = CliRunner().invoke(datasets_app, ["download", dataset])

    assert result.exit_code == 2
    fetch.assert_not_called()


@pytest.mark.parametrize(("dataset", "version"), [("demo", None), ("demo@v1", "v1")])
def test_download_preserves_valid_reference(dataset: str, version: str | None) -> None:
    with patch(
        "harbor.cli.download._download_dataset", new_callable=AsyncMock
    ) as fetch:
        result = CliRunner().invoke(
            datasets_app, ["download", dataset, "--repo", "acme/registry@main"]
        )

    assert result.exit_code == 0, result.exception
    fetch.assert_awaited_once_with(
        name="demo",
        version=version,
        overwrite=False,
        output_dir=Path("."),
        registry_url=None,
        registry_path=None,
        export=True,
        repo="acme/registry@main",
    )


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--repo", "acme/[bold]registry"),
        ("--registry-url", "https://example.com/[bold]registry"),
        ("--registry-path", "[bold]registry.json"),
    ],
)
def test_list_registry_banner_preserves_literal_text(flag: str, value: str) -> None:
    with patch(
        "harbor.registry.client.factory.RegistryClientFactory.create"
    ) as factory:
        factory.return_value.list_datasets = AsyncMock(return_value=[])
        result = CliRunner().invoke(datasets_app, ["list", flag, value])

    assert result.exit_code == 0, result.exception
    assert value in result.stdout


def test_list_registry_error_preserves_literal_text() -> None:
    error = RuntimeError("Registry [bold]unavailable")
    with patch(
        "harbor.registry.client.factory.RegistryClientFactory.create"
    ) as factory:
        factory.return_value.list_datasets = AsyncMock(side_effect=error)
        result = CliRunner().invoke(datasets_app, ["list", "--legacy"])

    assert result.exception is error
    assert str(error) in result.stdout


@pytest.mark.parametrize(
    "package",
    [
        "",
        " ",
        "demo",
        "/",
        "/demo",
        "org/",
        "org/demo/other",
        "o rg/demo",
        "org/de mo",
        "org/de\x00mo",
        "org/de\x7fmo",
        "org/de\x85mo",
        "org/de\u2003mo",
    ],
)
def test_visibility_rejects_invalid_package_format(package: str) -> None:
    with patch("harbor.api.client.create_client") as create_client:
        result = CliRunner().invoke(datasets_app, ["visibility", package])

    assert result.exit_code == 1
    create_client.assert_not_called()


def _visibility_client(**package_methods: AsyncMock) -> MagicMock:
    client = MagicMock()
    client.packages = SimpleNamespace(**package_methods)
    client.__aenter__.return_value = client
    return client


@pytest.mark.parametrize("found", [False, True])
def test_visibility_query_preserves_literal_text_and_closes(found: bool) -> None:
    package = "acme/[bold]demo"
    current = "[italic]private"
    client = _visibility_client(
        get=AsyncMock(
            return_value=SimpleNamespace(visibility=current) if found else None
        )
    )
    with patch("harbor.api.client.create_client", return_value=client):
        result = CliRunner().invoke(datasets_app, ["visibility", package])

    assert result.exit_code == (0 if found else 1)
    assert package in result.stdout
    if found:
        assert current in result.stdout
    client.packages.get.assert_awaited_once_with(
        organization_name="acme", name="[bold]demo"
    )
    client.__aexit__.assert_awaited_once()


@pytest.mark.parametrize("flag", ["--public", "--toggle"])
@pytest.mark.parametrize("proceed", [False, True])
def test_visibility_prompt_and_result_preserve_literal_text_and_close(
    flag: str, proceed: bool
) -> None:
    package = "acme/[bold]demo"
    old, new = "[italic]private", "[bold]public"
    client = _visibility_client(
        get=AsyncMock(return_value=SimpleNamespace(visibility="private")),
        get_private_task_count=AsyncMock(return_value=1),
        set_visibility=AsyncMock(
            return_value=SimpleNamespace(
                old_visibility=old, new_visibility=new, cascaded_packages=["task"]
            )
        ),
    )
    with (
        patch("harbor.api.client.create_client", return_value=client),
        patch("harbor.api.client.require_api_credential"),
    ):
        result = CliRunner().invoke(
            datasets_app,
            ["visibility", package, flag],
            input="y\n" if proceed else "n\n",
        )

    assert result.exit_code == 0, result.exception
    assert package in result.stdout
    if proceed:
        assert old in result.stdout
        assert result.stdout.count(new) == 2
        client.packages.set_visibility.assert_awaited_once_with(
            organization_name="acme",
            name="[bold]demo",
            visibility="public" if flag == "--public" else None,
            toggle=flag == "--toggle",
            cascade=True,
        )
    else:
        client.packages.set_visibility.assert_not_awaited()
    client.__aexit__.assert_awaited_once()


@pytest.mark.parametrize("credential_failure", [False, True])
def test_visibility_errors_preserve_literal_text_and_close(
    credential_failure: bool,
) -> None:
    message = "[bold]unavailable"
    client = _visibility_client(
        set_visibility=AsyncMock(
            side_effect=HarborAPIError(status_code=500, body={"detail": message})
        ),
    )
    with (
        patch("harbor.api.client.create_client", return_value=client),
        patch(
            "harbor.api.client.require_api_credential",
            side_effect=RuntimeError(message) if credential_failure else None,
        ),
    ):
        result = CliRunner().invoke(
            datasets_app, ["visibility", "acme/demo", "--private"]
        )

    assert result.exit_code == 1
    assert message in result.stdout
    if credential_failure:
        client.packages.set_visibility.assert_not_awaited()
    else:
        client.packages.set_visibility.assert_awaited_once()
    client.__aexit__.assert_awaited_once()
