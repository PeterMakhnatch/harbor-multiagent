import pytest
from pydantic import ValidationError

from harbor.hosted.config import (
    HostedAgentConfig,
    HostedEnvironmentConfig,
    HostedJobConfig,
    HostedRetryConfig,
    HostedTrialConfig,
    HostedVerifierConfig,
    JobSecretSource,
    SecretSelection,
)
from harbor.models.trial.config import VerifierConfig


VALID_ENV_NAMES = [
    "A",
    "_",
    "_PRIVATE",
    "A0",
    "A_",
    "OPENAI_API_KEY",
    "A" * 65,
]
INVALID_ENV_NAMES = [
    "",
    "0KEY",
    "9",
    "key",
    "Key",
    "API-KEY",
    " KEY",
    "KEY ",
    "KEY\t",
    "KEY\n",
    "KEY\r",
    "K\x00EY",
    "KEY\x1f",
    "KEY\x7f",
    "KÉY",
    "ÉKEY",
    "ＫＥＹ",
]
CONTROL_CHARACTERS = [0, 1, 8, 9, 10, 13, 27, 31, 127]
BLANK_STRINGS = ["", " ", "   ", "\t", "\n", "\r\n", "\u2003"]


def _selection(field: str, value: str) -> SecretSelection:
    payload = {"name": "SOURCE_KEY", "tag": "default", "as": "OUTPUT_KEY"}
    payload[field] = value
    return SecretSelection.model_validate(payload)


def _job_with_secret_key(name: str) -> HostedJobConfig:
    return HostedJobConfig.model_validate(
        {
            "job_secrets": {name: {"from_env": "LOCAL_SECRET"}},
            "agents": [
                {"secrets": [{"name": name, "tag": "default", "as": name}]}
            ],
        }
    )


@pytest.mark.parametrize("value", VALID_ENV_NAMES)
def test_job_secret_source_accepts_exact_env_name_boundaries(value: str) -> None:
    assert JobSecretSource(from_env=value).from_env == value


@pytest.mark.parametrize("value", INVALID_ENV_NAMES)
def test_job_secret_source_rejects_invalid_env_names(value: str) -> None:
    with pytest.raises(ValidationError, match="from_env"):
        JobSecretSource(from_env=value)


@pytest.mark.parametrize("value", VALID_ENV_NAMES)
def test_job_secret_keys_accept_exact_env_name_boundaries(value: str) -> None:
    assert value in _job_with_secret_key(value).job_secrets


@pytest.mark.parametrize("value", INVALID_ENV_NAMES)
def test_job_secret_keys_reject_invalid_env_names(value: str) -> None:
    with pytest.raises(ValidationError):
        HostedJobConfig.model_validate(
            {"job_secrets": {value: {"from_env": "LOCAL_SECRET"}}}
        )


@pytest.mark.parametrize("field", ["name", "as"])
@pytest.mark.parametrize("value", VALID_ENV_NAMES)
def test_secret_names_accept_exact_env_name_boundaries(
    field: str, value: str
) -> None:
    selection = _selection(field, value)
    assert selection.model_dump(by_alias=True)[field] == value


@pytest.mark.parametrize("field", ["name", "as"])
@pytest.mark.parametrize("value", INVALID_ENV_NAMES)
def test_secret_names_reject_invalid_env_names(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        _selection(field, value)


@pytest.mark.parametrize("value", [None, "acme", " acme ", "acme org", "équipe"])
def test_organization_preserves_valid_values(value: str | None) -> None:
    assert HostedJobConfig(organization=value).organization == value


@pytest.mark.parametrize("value", BLANK_STRINGS)
def test_organization_rejects_blank_strings(value: str) -> None:
    with pytest.raises(ValidationError, match="organization"):
        HostedJobConfig(organization=value)


@pytest.mark.parametrize("control", CONTROL_CHARACTERS)
def test_organization_rejects_ascii_control_characters(control: int) -> None:
    with pytest.raises(ValidationError, match="organization"):
        HostedJobConfig(organization=f"acme{chr(control)}org")


@pytest.mark.parametrize("field", ["name", "tag", "as"])
@pytest.mark.parametrize("value", BLANK_STRINGS)
def test_secret_selection_rejects_blank_fields(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        _selection(field, value)


@pytest.mark.parametrize("field", ["name", "tag", "as"])
@pytest.mark.parametrize("control", CONTROL_CHARACTERS)
def test_secret_selection_rejects_ascii_control_characters(
    field: str, control: int
) -> None:
    prefix = "a" if field == "tag" else "A"
    with pytest.raises(ValidationError):
        _selection(field, f"{prefix}{chr(control)}b")


JOB_NUMERIC_FIELDS = [
    "n_attempts",
    "timeout_multiplier",
    "agent_timeout_multiplier",
    "verifier_timeout_multiplier",
    "agent_setup_timeout_multiplier",
    "environment_build_timeout_multiplier",
    "n_concurrent_trials",
]
TRIAL_NUMERIC_FIELDS = [
    "timeout_multiplier",
    "agent_timeout_multiplier",
    "verifier_timeout_multiplier",
    "agent_setup_timeout_multiplier",
    "environment_build_timeout_multiplier",
]
AGENT_NUMERIC_FIELDS = [
    "n_concurrent",
    "override_timeout_sec",
    "override_setup_timeout_sec",
    "max_timeout_sec",
]
ENVIRONMENT_NUMERIC_FIELDS = [
    "override_cpus",
    "override_memory_mb",
    "override_storage_mb",
    "override_gpus",
]
RETRY_NUMERIC_FIELDS = [
    "max_retries",
    "wait_multiplier",
    "min_wait_sec",
    "max_wait_sec",
]
VERIFIER_NUMERIC_FIELDS = ["override_timeout_sec", "max_timeout_sec"]


def _model_with_verifier(model, verifier: object):
    payload: dict[str, object] = {"verifier": verifier}
    if model is HostedTrialConfig:
        payload.update(task={"path": "task"}, credential_mode="direct")
    return model.model_validate(payload)


@pytest.mark.parametrize("field", JOB_NUMERIC_FIELDS)
@pytest.mark.parametrize("value", [True, False])
def test_hosted_job_rejects_boolean_numeric_fields(field: str, value: bool) -> None:
    with pytest.raises(ValidationError, match=field):
        HostedJobConfig.model_validate({field: value})


@pytest.mark.parametrize("field", TRIAL_NUMERIC_FIELDS)
@pytest.mark.parametrize("value", [True, False])
def test_hosted_trial_rejects_boolean_numeric_fields(field: str, value: bool) -> None:
    with pytest.raises(ValidationError, match=field):
        HostedTrialConfig.model_validate(
            {"task": {"path": "task"}, "credential_mode": "direct", field: value}
        )


@pytest.mark.parametrize("field", AGENT_NUMERIC_FIELDS)
@pytest.mark.parametrize("value", [True, False])
def test_hosted_agent_rejects_boolean_numeric_fields(field: str, value: bool) -> None:
    with pytest.raises(ValidationError, match=field):
        HostedAgentConfig.model_validate({field: value})


@pytest.mark.parametrize("field", ENVIRONMENT_NUMERIC_FIELDS)
@pytest.mark.parametrize("value", [True, False])
def test_hosted_environment_rejects_boolean_numeric_fields(
    field: str, value: bool
) -> None:
    with pytest.raises(ValidationError, match=field):
        HostedEnvironmentConfig.model_validate({field: value})


@pytest.mark.parametrize("field", RETRY_NUMERIC_FIELDS)
@pytest.mark.parametrize("value", [True, False])
def test_hosted_retry_rejects_boolean_numeric_fields(field: str, value: bool) -> None:
    with pytest.raises(ValidationError, match=field):
        HostedRetryConfig.model_validate({field: value})


@pytest.mark.parametrize("field", VERIFIER_NUMERIC_FIELDS)
@pytest.mark.parametrize("value", [True, False])
def test_hosted_verifier_rejects_boolean_numeric_fields(
    field: str, value: bool
) -> None:
    with pytest.raises(ValidationError, match=field):
        HostedVerifierConfig.model_validate({field: value})


@pytest.mark.parametrize("model", [HostedJobConfig, HostedTrialConfig])
@pytest.mark.parametrize("field", VERIFIER_NUMERIC_FIELDS)
@pytest.mark.parametrize("value", [True, False])
def test_nested_verifier_rejects_boolean_numeric_fields(
    model, field: str, value: bool
) -> None:
    with pytest.raises(ValidationError, match=field):
        _model_with_verifier(model, {field: value})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("n_attempts", 2),
        ("timeout_multiplier", 1.5),
        ("agent_timeout_multiplier", 1.5),
        ("agent_timeout_multiplier", None),
        ("verifier_timeout_multiplier", None),
        ("agent_setup_timeout_multiplier", None),
        ("environment_build_timeout_multiplier", None),
        ("n_concurrent_trials", 3),
    ],
)
def test_hosted_job_preserves_valid_numeric_values(field: str, value: object) -> None:
    config = HostedJobConfig.model_validate({field: value})
    assert getattr(config, field) == value


@pytest.mark.parametrize("field", TRIAL_NUMERIC_FIELDS)
@pytest.mark.parametrize("value", [1.5])
def test_hosted_trial_preserves_valid_numeric_values(
    field: str, value: float | None
) -> None:
    config = HostedTrialConfig.model_validate(
        {"task": {"path": "task"}, "credential_mode": "direct", field: value}
    )
    assert getattr(config, field) == value


@pytest.mark.parametrize(
    "field",
    [
        "agent_timeout_multiplier",
        "verifier_timeout_multiplier",
        "agent_setup_timeout_multiplier",
        "environment_build_timeout_multiplier",
    ],
)
def test_hosted_trial_preserves_none_timeout_multipliers(field: str) -> None:
    config = HostedTrialConfig.model_validate(
        {"task": {"path": "task"}, "credential_mode": "direct", field: None}
    )
    assert getattr(config, field) is None


@pytest.mark.parametrize("field", AGENT_NUMERIC_FIELDS)
@pytest.mark.parametrize("value", [2, None])
def test_hosted_agent_preserves_valid_numeric_values(
    field: str, value: int | None
) -> None:
    config = HostedAgentConfig.model_validate({field: value})
    assert getattr(config, field) == value


@pytest.mark.parametrize("field", ENVIRONMENT_NUMERIC_FIELDS)
@pytest.mark.parametrize("value", [2, None])
def test_hosted_environment_preserves_valid_numeric_values(
    field: str, value: int | None
) -> None:
    config = HostedEnvironmentConfig.model_validate({field: value})
    assert getattr(config, field) == value


@pytest.mark.parametrize("field", RETRY_NUMERIC_FIELDS)
def test_hosted_retry_preserves_valid_numeric_values(field: str) -> None:
    config = HostedRetryConfig.model_validate({field: 2})
    assert getattr(config, field) == 2


@pytest.mark.parametrize("field", VERIFIER_NUMERIC_FIELDS)
@pytest.mark.parametrize("value", [1.5, None])
def test_hosted_verifier_preserves_valid_numeric_values(
    field: str, value: float | None
) -> None:
    config = HostedVerifierConfig.model_validate({field: value})
    assert getattr(config, field) == value


@pytest.mark.parametrize("model", [HostedJobConfig, HostedTrialConfig])
@pytest.mark.parametrize("field", VERIFIER_NUMERIC_FIELDS)
@pytest.mark.parametrize("value", [1.5, None])
def test_nested_verifier_preserves_valid_numeric_values(
    model, field: str, value: float | None
) -> None:
    config = _model_with_verifier(model, {field: value})
    assert isinstance(config.verifier, HostedVerifierConfig)
    assert getattr(config.verifier, field) == value


@pytest.mark.parametrize("model", [HostedJobConfig, HostedTrialConfig])
def test_nested_verifier_accepts_portable_model(model) -> None:
    verifier = VerifierConfig(
        override_timeout_sec=1.5,
        env={"SECRET_TOKEN": "unredacted"},
    )
    config = _model_with_verifier(model, verifier)
    assert isinstance(config.verifier, HostedVerifierConfig)
    assert config.verifier.override_timeout_sec == 1.5
    assert config.verifier.env == {"SECRET_TOKEN": "unredacted"}
