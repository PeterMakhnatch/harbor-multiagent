import traceback
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from harbor.environments.base import BaseEnvironment
from harbor.environments.capabilities import (
    EnvironmentCapabilities,
    EnvironmentResourceCapabilities,
)
from harbor.environments.factory import EnvironmentFactory, _ENVIRONMENT_REGISTRY
from harbor.environments.options import EnvironmentOptions
from harbor.environments.ssh import StreamHandle
from harbor.models.environment_type import EnvironmentType
from harbor.models.task.config import EnvironmentConfig
from harbor.models.trial.config import EnvironmentConfig as TrialEnvironmentConfig
from harbor.models.trial.config import ResourceMode
from harbor.models.trial.paths import TrialPaths

pytestmark = pytest.mark.unit
_SECRET = "secret_marker_7193"


def _assert_redacted(error):
    assert _SECRET not in "".join(traceback.format_exception(error))


class _LegacyProvider(BaseEnvironment):
    def __init__(self, *, custom_setting=None, **kwargs):
        self.custom_setting = custom_setting
        super().__init__(**kwargs)

    @staticmethod
    def type():
        return "custom"

    @property
    def capabilities(self):
        return EnvironmentCapabilities(mounted=True)

    def _validate_definition(self):
        pass

    async def start(self, force_build):
        raise NotImplementedError

    async def stop(self, delete):
        raise NotImplementedError

    async def exec(self, command, **kwargs):
        raise NotImplementedError

    async def upload_file(self, source_path, target_path):
        raise NotImplementedError

    async def upload_dir(self, source_dir, target_dir):
        raise NotImplementedError

    async def download_file(self, source_path, target_path):
        raise NotImplementedError

    async def download_dir(self, source_dir, target_dir):
        raise NotImplementedError


class _DeclaredOptions(EnvironmentOptions):
    region: str


class _DeclaredProvider(_LegacyProvider):
    options_model = _DeclaredOptions


@pytest.fixture
def runtime_inputs(tmp_path):
    return {
        "environment_dir": tmp_path,
        "environment_name": "factory-demo",
        "session_id": "session",
        "trial_paths": TrialPaths(tmp_path / "trial"),
        "task_env_config": EnvironmentConfig(),
    }


def test_registry_names_do_not_import_providers(monkeypatch):
    load = Mock(side_effect=AssertionError("must not import providers"))
    monkeypatch.setattr("harbor.environments.factory.importlib.import_module", load)
    assert EnvironmentFactory.registered_names() == sorted(
        entry.value for entry in _ENVIRONMENT_REGISTRY
    )
    load.assert_not_called()


def test_builtin_lookup_accepts_registered_string(monkeypatch):
    module = SimpleNamespace(DockerEnvironment=_LegacyProvider)
    load = Mock(return_value=module)
    monkeypatch.setattr("harbor.environments.factory.importlib.import_module", load)
    assert EnvironmentFactory.get_environment_class("docker") is _LegacyProvider
    load.assert_called_once_with(_ENVIRONMENT_REGISTRY[EnvironmentType.DOCKER].module)


def test_missing_registry_entry_rejected(monkeypatch):
    monkeypatch.delitem(_ENVIRONMENT_REGISTRY, EnvironmentType.DOCKER)
    with pytest.raises(ValueError, match="Unsupported environment type"):
        EnvironmentFactory.resource_capabilities(EnvironmentType.DOCKER)


@pytest.mark.parametrize("symbol", [None, object])
def test_builtin_lookup_checks_class_contract(monkeypatch, symbol):
    monkeypatch.setattr(
        "harbor.environments.factory.importlib.import_module",
        Mock(return_value=SimpleNamespace(DockerEnvironment=symbol)),
    )
    with pytest.raises(TypeError, match="must (be a class|subclass BaseEnvironment)"):
        EnvironmentFactory.get_environment_class(EnvironmentType.DOCKER)


def test_builtin_missing_class_has_context(monkeypatch):
    monkeypatch.setattr(
        "harbor.environments.factory.importlib.import_module",
        Mock(return_value=SimpleNamespace()),
    )
    with pytest.raises(ImportError, match="Failed to resolve class.*docker"):
        EnvironmentFactory.get_environment_class(EnvironmentType.DOCKER)


@pytest.mark.parametrize(
    "environment_type", [EnvironmentType.DOCKER, EnvironmentType.E2B]
)
def test_builtin_import_error_redacted_with_install_hint(monkeypatch, environment_type):
    monkeypatch.setattr(
        "harbor.environments.factory.importlib.import_module",
        Mock(side_effect=ImportError(_SECRET)),
    )
    with pytest.raises(ImportError, match=environment_type.value) as caught:
        EnvironmentFactory.get_environment_class(environment_type)
    _assert_redacted(caught.value)
    if environment_type == EnvironmentType.E2B:
        assert "harbor[e2b]" in str(caught.value)


@pytest.mark.parametrize(
    "method", ["lookup", "preflight", "capabilities", "ssh", "create"]
)
@pytest.mark.parametrize("selector", [_SECRET, [_SECRET], True])
def test_invalid_selector_fails_with_safe_diagnostic(runtime_inputs, method, selector):
    with pytest.raises(ValueError, match="Unsupported environment type") as caught:
        if method == "lookup":
            EnvironmentFactory.get_environment_class(selector)
        elif method == "preflight":
            EnvironmentFactory.run_preflight(selector)
        elif method == "capabilities":
            EnvironmentFactory.resource_capabilities(selector)
        elif method == "ssh":
            EnvironmentFactory.connect_ssh(
                StreamHandle.model_construct(provider=selector, reference={})
            )
        else:
            EnvironmentFactory.create_environment(selector, **runtime_inputs)
    _assert_redacted(caught.value)


@pytest.mark.parametrize("path", [" ", f"{_SECRET}:bad:class", [_SECRET]])
def test_invalid_import_path_is_rejected_before_loading(monkeypatch, path):
    load = Mock()
    monkeypatch.setattr("harbor.utils.import_path.import_symbol", load)
    with pytest.raises(ValueError, match="import_path") as caught:
        EnvironmentFactory.get_environment_class(import_path=path)
    _assert_redacted(caught.value)
    load.assert_not_called()


@pytest.mark.parametrize("error", [ImportError(_SECRET), RuntimeError(_SECRET)])
def test_custom_import_failure_is_redacted(monkeypatch, error):
    monkeypatch.setattr(
        "harbor.environments.factory.importlib.import_module", Mock(side_effect=error)
    )
    with pytest.raises(ValueError, match="Failed to import module") as caught:
        EnvironmentFactory.get_environment_class(import_path=f"{_SECRET}:Provider")
    _assert_redacted(caught.value)


def test_custom_missing_class_is_redacted(monkeypatch):
    monkeypatch.setattr(
        "harbor.environments.factory.importlib.import_module",
        Mock(return_value=SimpleNamespace()),
    )
    with pytest.raises(ValueError, match="has no class") as caught:
        EnvironmentFactory.get_environment_class(import_path=f"custom:{_SECRET}")
    _assert_redacted(caught.value)


def test_import_path_precedes_invalid_type(monkeypatch):
    load = Mock(return_value=_LegacyProvider)
    monkeypatch.setattr("harbor.utils.import_path.import_symbol", load)
    assert (
        EnvironmentFactory.get_environment_class(_SECRET, "custom:Provider")
        is _LegacyProvider
    )
    load.assert_called_once_with("custom:Provider")


@pytest.mark.parametrize("entry", ["builtin", "custom"])
@pytest.mark.parametrize(
    "field,value",
    [("cpus", True), ("memory_mb", -1), ("storage_mb", 0), ("gpus", _SECRET)],
)
def test_constructor_rejects_invalid_task_resource_defaults(
    monkeypatch, runtime_inputs, entry, field, value
):
    load = Mock()
    monkeypatch.setattr("harbor.environments.factory._load_environment_class", load)
    monkeypatch.setattr("harbor.utils.import_path.import_symbol", load)
    runtime_inputs["task_env_config"] = EnvironmentConfig.model_construct(
        **{field: value}
    )
    with pytest.raises(ValueError, match=field) as caught:
        if entry == "builtin":
            EnvironmentFactory.create_environment(
                EnvironmentType.DOCKER, **runtime_inputs
            )
        else:
            EnvironmentFactory.create_environment_from_import_path(
                "custom:Provider", **runtime_inputs
            )
    _assert_redacted(caught.value)
    load.assert_not_called()


@pytest.mark.parametrize("entry", ["builtin", "custom", "config"])
def test_constructor_rejects_blank_name(monkeypatch, runtime_inputs, entry):
    load = Mock()
    monkeypatch.setattr("harbor.environments.factory._load_environment_class", load)
    monkeypatch.setattr("harbor.utils.import_path.import_symbol", load)
    runtime_inputs["environment_name"] = " \t"
    with pytest.raises(ValueError, match="environment_name"):
        if entry == "builtin":
            EnvironmentFactory.create_environment(
                EnvironmentType.DOCKER, **runtime_inputs
            )
        elif entry == "custom":
            EnvironmentFactory.create_environment_from_import_path(
                "custom:Provider", **runtime_inputs
            )
        else:
            EnvironmentFactory.create_environment_from_config(
                TrialEnvironmentConfig(type=EnvironmentType.DOCKER), **runtime_inputs
            )
    load.assert_not_called()


@pytest.mark.parametrize(
    "field,value",
    [
        ("override_cpus", 10**400),
        ("override_memory_mb", 0),
        ("override_storage_mb", _SECRET),
        ("override_gpus", True),
    ],
)
def test_preflight_validates_overrides_even_for_legacy_provider(
    monkeypatch, field, value
):
    monkeypatch.setattr(
        "harbor.utils.import_path.import_symbol", Mock(return_value=_LegacyProvider)
    )
    config = TrialEnvironmentConfig.model_construct(
        import_path="custom:Provider", **{field: value}
    )
    with pytest.raises(ValueError, match=field.removeprefix("override_")) as caught:
        EnvironmentFactory.validate_resource_policies(config)
    _assert_redacted(caught.value)


def test_invalid_policy_does_not_expose_value_or_bypass_legacy_provider(monkeypatch):
    monkeypatch.setattr(
        "harbor.utils.import_path.import_symbol", Mock(return_value=_LegacyProvider)
    )
    config = TrialEnvironmentConfig.model_construct(
        import_path="custom:Provider", memory_enforcement_policy=_SECRET
    )
    with pytest.raises(ValueError, match="memory_enforcement_policy") as caught:
        EnvironmentFactory.validate_resource_policies(config)
    _assert_redacted(caught.value)


@pytest.mark.parametrize("policy", [ResourceMode.AUTO, ResourceMode.IGNORE])
def test_legacy_granularity_matches_constructor(monkeypatch, policy):
    monkeypatch.setattr(
        "harbor.utils.import_path.import_symbol", lambda _: _LegacyProvider
    )
    config = TrialEnvironmentConfig(
        import_path=f"{_SECRET}:Provider",
        override_cpus=0.5,
        cpu_enforcement_policy=policy,
    )
    if policy == ResourceMode.IGNORE:
        EnvironmentFactory.validate_resource_policies(config)
    else:
        with pytest.raises(
            ValueError, match="override_cpus.*whole CPU cores"
        ) as caught:
            EnvironmentFactory.validate_resource_policies(config)
        _assert_redacted(caught.value)


def test_custom_granularity_context_is_safe(monkeypatch):
    class WholeCoreProvider(_LegacyProvider):
        @classmethod
        def resource_capabilities(cls):
            return EnvironmentResourceCapabilities()

    monkeypatch.setattr(
        "harbor.utils.import_path.import_symbol", Mock(return_value=WholeCoreProvider)
    )
    config = TrialEnvironmentConfig(
        import_path=f"{_SECRET}:Provider", override_cpus=0.5
    )
    with pytest.raises(
        ValueError, match="Custom environment.*whole CPU cores"
    ) as caught:
        EnvironmentFactory.validate_resource_policies(config)
    _assert_redacted(caught.value)
    config.cpu_enforcement_policy = ResourceMode.IGNORE
    EnvironmentFactory.validate_resource_policies(config)


@pytest.mark.parametrize("entry", ["validate", "preflight", "create"])
def test_invalid_common_option_is_rejected_without_secret(runtime_inputs, entry):
    config = TrialEnvironmentConfig(
        type=EnvironmentType.DOCKER, kwargs={"auto_mounting": _SECRET}
    )
    with pytest.raises(ValueError, match="auto_mounting must be a boolean") as caught:
        if entry == "validate":
            EnvironmentFactory.validate_options(config)
        elif entry == "preflight":
            EnvironmentFactory.run_preflight(config.type, kwargs=config.kwargs)
        else:
            EnvironmentFactory.create_environment_from_config(config, **runtime_inputs)
    _assert_redacted(caught.value)


@pytest.mark.parametrize("entry", ["validate", "create"])
def test_malformed_options_mapping_is_rejected(runtime_inputs, entry):
    config = TrialEnvironmentConfig.model_construct(
        type=EnvironmentType.DOCKER, kwargs=[_SECRET]
    )
    with pytest.raises(ValueError, match="kwargs must be a dictionary") as caught:
        if entry == "validate":
            EnvironmentFactory.validate_options(config)
        else:
            EnvironmentFactory.create_environment_from_config(config, **runtime_inputs)
    _assert_redacted(caught.value)


def test_config_constructor_validates_effective_resource_overrides(
    monkeypatch, runtime_inputs
):
    load = Mock(return_value=_LegacyProvider)
    monkeypatch.setattr("harbor.utils.import_path.import_symbol", load)
    config = TrialEnvironmentConfig(
        import_path="custom:Provider", override_memory_mb=512
    )
    with pytest.raises(ValueError, match="memory_mb") as caught:
        EnvironmentFactory.create_environment_from_config(
            config, **runtime_inputs, override_memory_mb=_SECRET
        )
    _assert_redacted(caught.value)
    load.assert_not_called()


@pytest.mark.parametrize("import_path", [None, "custom:Provider"])
def test_effective_options_and_runtime_overrides_keep_precedence(
    monkeypatch, runtime_inputs, import_path
):
    monkeypatch.setattr(
        "harbor.environments.factory._load_environment_class",
        lambda _: _DeclaredProvider,
    )
    monkeypatch.setattr(
        "harbor.utils.import_path.import_symbol", lambda _: _DeclaredProvider
    )
    config = TrialEnvironmentConfig(
        type=EnvironmentType.DOCKER,
        import_path=import_path,
        override_cpus=2,
        kwargs={"auto_mounting": _SECRET, "region": "east", "override_cpus": 3},
    )
    environment = EnvironmentFactory.create_environment_from_config(
        config, **runtime_inputs, auto_mounting=True, region="west", override_cpus=4
    )
    assert isinstance(environment.options, _DeclaredOptions)
    assert environment.options.region == "west"
    assert environment.auto_mounting is True
    assert environment.task_env_config.cpus == 4


def test_legacy_options_and_resource_metadata_remain_supported(
    monkeypatch, runtime_inputs
):
    monkeypatch.setattr(
        "harbor.utils.import_path.import_symbol", lambda _: _LegacyProvider
    )
    config = TrialEnvironmentConfig(
        import_path="custom:Provider", kwargs={"custom_setting": _SECRET}
    )
    EnvironmentFactory.validate_options(config)
    EnvironmentFactory.validate_resource_policies(config)
    environment = EnvironmentFactory.create_environment_from_config(
        config, **runtime_inputs
    )
    assert environment.options is None
    assert environment.custom_setting == _SECRET
