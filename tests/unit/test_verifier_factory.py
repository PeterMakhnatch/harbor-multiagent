from unittest.mock import MagicMock

import pytest

from harbor.models.trial.config import VerifierConfig
from harbor.models.verifier.result import VerifierResult
from harbor.verifier.base import BaseVerifier
from harbor.verifier.factory import VerifierFactory
from harbor.verifier.verifier import Verifier


class CustomVerifier(BaseVerifier):
    def __init__(
        self,
        task,
        trial_paths,
        environment,
        override_env=None,
        logger=None,
        verifier_env=None,
        step_name=None,
        custom_flag: bool = False,
    ):
        super().__init__(
            task=task,
            trial_paths=trial_paths,
            environment=environment,
            override_env=override_env,
            logger=logger,
            verifier_env=verifier_env,
            step_name=step_name,
        )
        self.custom_flag = custom_flag

    async def verify(self):
        return VerifierResult(rewards={"reward": 1.0})


class FilteringVerifier(CustomVerifier):
    def __init__(
        self, *, include_logs=None, exclude_logs=None, custom_label="", **kwargs
    ):
        super().__init__(**kwargs)
        self.include_logs = include_logs
        self.exclude_logs = exclude_logs
        self.custom_label = custom_label


class NonBaseVerifier:
    async def verify(self):
        return VerifierResult(rewards={"reward": 1.0})


def _build_args():
    return {
        "task": MagicMock(),
        "trial_paths": MagicMock(),
        "environment": MagicMock(),
        "override_env": {"OPENAI_API_KEY": "secret"},
        "logger": MagicMock(),
        "verifier_env": {"MODEL": "judge"},
        "step_name": "grade",
    }


@pytest.mark.unit
def test_create_verifier_from_config_uses_builtin_verifier():
    args = _build_args()
    verifier = VerifierFactory.create_verifier_from_config(
        VerifierConfig(),
        **args,
    )
    assert isinstance(verifier, Verifier)
    assert verifier.task is args["task"]


@pytest.mark.unit
def test_create_verifier_from_config_passes_log_filters_to_builtin_verifier():
    verifier = VerifierFactory.create_verifier_from_config(
        VerifierConfig(include_logs=["reward*"], exclude_logs=["*.tmp"]),
        **_build_args(),
    )
    assert isinstance(verifier, Verifier)
    assert verifier.include_logs == ["reward*"]
    assert verifier.exclude_logs == ["*.tmp"]


@pytest.mark.unit
def test_create_verifier_from_config_omits_unset_log_filters_for_custom_verifier():
    config = VerifierConfig(
        import_path="tests.unit.test_verifier_factory:CustomVerifier",
    )
    verifier = VerifierFactory.create_verifier_from_config(config, **_build_args())
    assert isinstance(verifier, CustomVerifier)


@pytest.mark.unit
def test_create_verifier_from_config_rejects_kwargs_without_import_path():
    config = VerifierConfig(kwargs={"foo": "bar"})

    with pytest.raises(ValueError, match="Verifier kwargs require") as exc_info:
        VerifierFactory.create_verifier_from_config(
            config,
            **_build_args(),
        )

    assert "foo" in str(exc_info.value)


@pytest.mark.unit
def test_create_verifier_from_config_uses_base_verifier_args_and_kwargs():
    config = VerifierConfig(
        import_path="tests.unit.test_verifier_factory:CustomVerifier",
        kwargs={"custom_flag": True},
    )

    args = _build_args()
    verifier = VerifierFactory.create_verifier_from_config(
        config,
        **args,
    )

    assert isinstance(verifier, CustomVerifier)
    assert verifier.custom_flag is True
    assert verifier.task is args["task"]
    assert verifier.step_name == "grade"


@pytest.mark.unit
def test_create_verifier_from_config_requires_base_verifier_subclass():
    config = VerifierConfig(
        import_path="tests.unit.test_verifier_factory:NonBaseVerifier",
    )

    with pytest.raises(TypeError, match="must subclass BaseVerifier"):
        VerifierFactory.create_verifier_from_config(
            config,
            **_build_args(),
        )


@pytest.mark.unit
def test_verifier_config_serializes_extension_fields_only_when_set():
    assert "import_path" not in VerifierConfig().model_dump(mode="json")
    assert "kwargs" not in VerifierConfig().model_dump(mode="json")

    config = VerifierConfig(
        import_path="tests.unit.test_verifier_factory:CustomVerifier",
        kwargs={"custom_flag": True},
    )

    assert config.model_dump(mode="json")["import_path"] == (
        "tests.unit.test_verifier_factory:CustomVerifier"
    )
    assert config.model_dump(mode="json")["kwargs"] == {"custom_flag": True}


@pytest.mark.unit
def test_create_verifier_from_import_path_requires_colon():
    with pytest.raises(ValueError, match="module.path:ClassName"):
        VerifierFactory.create_verifier_from_import_path(
            "invalid.path",
            **_build_args(),
        )


@pytest.mark.unit
def test_create_verifier_from_import_path_raises_for_missing_class():
    with pytest.raises(ValueError, match="has no class"):
        VerifierFactory.create_verifier_from_import_path(
            "pathlib:MissingVerifier",
            **_build_args(),
        )


@pytest.mark.unit
@pytest.mark.parametrize("from_config", [False, True])
@pytest.mark.parametrize(
    "import_path",
    [
        "",
        " ",
        " module:Class",
        "module:Class ",
        "module:Cl ass",
        "module:\nClass",
        "module:\x00Class",
        "module:\x7fClass",
        "module:\x80Class",
        "module:\u00a0Class",
    ],
)
def test_verifier_factory_rejects_invalid_import_path_before_loading(
    monkeypatch, from_config, import_path
):
    loader = MagicMock(side_effect=AssertionError("Unexpected import"))
    monkeypatch.setattr("harbor.verifier.factory.import_class", loader)

    with pytest.raises(ValueError, match="import_path"):
        if from_config:
            VerifierFactory.create_verifier_from_config(
                VerifierConfig(import_path=import_path), **_build_args()
            )
        else:
            VerifierFactory.create_verifier_from_import_path(
                import_path, **_build_args()
            )


@pytest.mark.unit
@pytest.mark.parametrize("import_path", [None, 123, b"module:Class"])
def test_create_verifier_from_import_path_rejects_non_string(import_path):
    with pytest.raises(ValueError, match="import_path.*string"):
        VerifierFactory.create_verifier_from_import_path(import_path, **_build_args())


@pytest.mark.unit
@pytest.mark.parametrize(
    "import_path", [None, "tests.unit.test_verifier_factory:CustomVerifier"]
)
@pytest.mark.parametrize(
    "key",
    [
        "task",
        "trial_paths",
        "environment",
        "override_env",
        "logger",
        "verifier_env",
        "step_name",
        "include_logs",
        "exclude_logs",
        "import_path",
    ],
)
def test_create_verifier_from_config_rejects_reserved_config_kwargs(import_path, key):
    config = VerifierConfig(import_path=import_path, kwargs={key: None})
    with pytest.raises(ValueError, match=rf"config\.kwargs.*reserved.*{key}"):
        VerifierFactory.create_verifier_from_config(config, **_build_args())


@pytest.mark.unit
@pytest.mark.parametrize(
    "import_path", [None, "tests.unit.test_verifier_factory:FilteringVerifier"]
)
@pytest.mark.parametrize("key", ["include_logs", "exclude_logs", "import_path"])
def test_create_verifier_from_config_rejects_reserved_forwarded_kwargs(
    import_path, key
):
    config = VerifierConfig(
        import_path=import_path, include_logs=["reward*"], exclude_logs=["*.tmp"]
    )
    with pytest.raises(ValueError, match=rf"kwargs.*reserved.*{key}"):
        VerifierFactory.create_verifier_from_config(
            config, **_build_args(), **{key: None}
        )


@pytest.mark.unit
@pytest.mark.parametrize("key", ["include_logs", "exclude_logs"])
def test_create_verifier_from_import_path_rejects_reserved_forwarded_kwargs(key):
    with pytest.raises(ValueError, match=rf"kwargs.*reserved.*{key}"):
        VerifierFactory.create_verifier_from_import_path(
            "tests.unit.test_verifier_factory:FilteringVerifier",
            **_build_args(),
            **{key: None},
        )


@pytest.mark.unit
def test_create_verifier_from_config_rejects_duplicate_custom_kwargs():
    config = VerifierConfig(
        import_path="tests.unit.test_verifier_factory:CustomVerifier",
        kwargs={"custom_flag": False},
    )
    with pytest.raises(ValueError, match="Duplicate verifier kwargs: custom_flag"):
        VerifierFactory.create_verifier_from_config(
            config, **_build_args(), custom_flag=True
        )


@pytest.mark.unit
def test_create_verifier_from_config_passes_filters_and_custom_kwargs():
    config = VerifierConfig(
        import_path="tests.unit.test_verifier_factory:FilteringVerifier",
        include_logs=["reward*"],
        exclude_logs=["*.tmp"],
        kwargs={"custom_flag": True},
    )
    args = _build_args()
    verifier = VerifierFactory.create_verifier_from_config(
        config, **args, custom_label="grade"
    )

    assert isinstance(verifier, FilteringVerifier)
    assert verifier.include_logs == config.include_logs
    assert verifier.exclude_logs == config.exclude_logs
    assert verifier.custom_flag is True
    assert verifier.custom_label == "grade"
    assert verifier.task is args["task"]
    assert verifier.trial_paths is args["trial_paths"]
    assert verifier.environment is args["environment"]
    assert verifier.override_env == args["override_env"]
    assert verifier.logger is args["logger"].getChild.return_value
    assert verifier.verifier_env == args["verifier_env"]
    assert verifier.step_name == args["step_name"]


@pytest.mark.unit
def test_create_verifier_from_import_path_passes_custom_kwargs():
    args = _build_args()
    verifier = VerifierFactory.create_verifier_from_import_path(
        "tests.unit.test_verifier_factory:CustomVerifier", **args, custom_flag=True
    )

    assert isinstance(verifier, CustomVerifier)
    assert verifier.custom_flag is True
    assert verifier.task is args["task"]
    assert verifier.step_name == args["step_name"]
