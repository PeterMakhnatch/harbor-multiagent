"""Hosted schema preservation and validation, without executing proxy rules."""

import pytest
from pydantic import ValidationError

from harbor.cli.config_sources import load_config_source
from harbor.hosted.config import (
    HostedEnvironmentConfig,
    HostedJobConfig,
    HostedTrialConfig,
)
from harbor.hosted.submit import dump_hosted_config
from harbor.models.job.config import JobConfig
from harbor.models.trial.config import EnvironmentConfig, TrialConfig

PROXY = {
    "judge.example.com": [
        {
            "match": {"path": {"startsWith": "/v1/"}, "method": ["POST"]},
            "transform": [
                {
                    "headers": {
                        "Authorization": "Bearer ${ JUDGE_API_KEY }; version=1",
                        "x-api-version": "2026-01-01",
                    }
                }
            ],
        }
    ]
}


@pytest.mark.parametrize("model", [HostedJobConfig, HostedTrialConfig])
def test_hosted_proxy_round_trip(model, monkeypatch) -> None:
    monkeypatch.setenv("JUDGE_API_KEY", "must-not-expand")
    agent = {
        "name": "oracle",
        "secrets": [{"name": "JUDGE_API_KEY", "tag": "default", "as": "JUDGE_API_KEY"}],
    }
    payload = {"credential_mode": "gateway", "environment": {"credential_proxy": PROXY}}
    if model is HostedTrialConfig:
        payload.update(task={"path": "example-task"}, agent=agent)
    else:
        payload["agents"] = [agent]

    config = model.model_validate(payload)
    assert isinstance(config.environment, HostedEnvironmentConfig)
    assert config.model_dump(mode="json")["environment"]["credential_proxy"] == PROXY
    restored = model.model_validate_json(config.model_dump_json())
    assert restored.environment == config.environment
    assert "must-not-expand" not in config.model_dump_json()
    if isinstance(config, HostedJobConfig):
        assert dump_hosted_config(config)["environment"]["credential_proxy"] == PROXY


def test_omitted_proxy_does_not_change_existing_payloads() -> None:
    for config in (
        HostedJobConfig(),
        HostedTrialConfig(task={"path": "task"}, credential_mode="direct"),
    ):
        assert config.environment.credential_proxy == {}
        assert "credential_proxy" not in config.model_dump(mode="json")["environment"]
    assert (
        "credential_proxy" not in dump_hosted_config(HostedJobConfig())["environment"]
    )


def test_portable_job_and_trial_configs_are_unchanged() -> None:
    for config in (
        JobConfig(environment={"credential_proxy": PROXY}),
        TrialConfig(task={"path": "task"}, environment={"credential_proxy": PROXY}),
    ):
        assert not hasattr(config.environment, "credential_proxy")


def test_base_environment_instance_is_accepted_without_mutation() -> None:
    environment = EnvironmentConfig(
        force_build=True, env={"OPENAI_API_KEY": "example-value"}
    )
    job = HostedJobConfig(environment=environment)
    trial = HostedTrialConfig(
        task={"path": "task"}, credential_mode="direct", environment=environment
    )
    assert environment.env == {"OPENAI_API_KEY": "example-value"}
    for config in (job, trial):
        assert config.environment.env == environment.env
        assert config.environment.force_build is True


def test_proxy_schema_is_advertised_for_both_hosted_models() -> None:
    for model in (HostedJobConfig, HostedTrialConfig):
        definitions = model.model_json_schema()["$defs"]
        assert (
            "credential_proxy" in definitions["HostedEnvironmentConfig"]["properties"]
        )
        assert "startsWith" in definitions["CredentialProxyPathMatch"]["properties"]
    assert "HostedEnvironmentConfig" not in JobConfig.model_json_schema()["$defs"]


def test_yaml_config_loading_preserves_references(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("JUDGE_API_KEY", "must-not-expand")
    path = tmp_path / "job.yaml"
    path.write_text("""\
environment:
  credential_proxy:
    judge.example.com:
      - transform:
          - headers:
              Authorization: "Bearer ${JUDGE_API_KEY}"
""")
    config = HostedJobConfig.model_validate(load_config_source(path))
    rule = config.environment.credential_proxy["judge.example.com"][0]
    assert rule.transform[0].headers["Authorization"] == "Bearer ${JUDGE_API_KEY}"
    assert rule.model_dump()["match"] == {}


@pytest.mark.parametrize("model", [HostedJobConfig, HostedTrialConfig])
def test_policy_values_are_preserved_for_hub_validation(model) -> None:
    # These intentionally include values the Hub may reject. The CLI must not
    # interpret, validate, sanitize, or silently discard the submitted policy.
    proxy = {
        "JUDGE.EXAMPLE.COM": [
            {
                "match": {
                    "path": {"startsWith": "/v1/%2e%2e/"},
                    "method": ["CUSTOM", "post"],
                },
                "transform": [
                    {
                        "headers": {
                            "Host": "${ CUSTOM_HOST }",
                            "Content-Type": "application/json",
                            "Accept-Encoding": "gzip",
                            "Authorization": "Bearer ${JUDGE_API_KEY@tag}",
                            "authorization": "${unrecognized.reference}",
                            "x bad": "${UNFINISHED",
                            "x-unsafe": "value-not-sanitized",
                        }
                    }
                ],
            }
        ],
        "judge.example.com": [],
        "*.example.com": [{"match": {}, "transform": [{"headers": {}}]}],
    }
    payload = {"environment": {"credential_proxy": proxy}}
    if model is HostedTrialConfig:
        payload.update(task={"path": "task"}, credential_mode="gateway")
    config = model.model_validate(payload)
    from copy import deepcopy

    expected = deepcopy(proxy)
    expected["JUDGE.EXAMPLE.COM"][0]["transform"][0]["headers"]["Authorization"] = (
        "Bearer ${ JUDGE_API_KEY@tag }"
    )
    assert config.model_dump(mode="json")["environment"]["credential_proxy"] == expected
    if isinstance(config, HostedJobConfig):
        assert dump_hosted_config(config)["environment"]["credential_proxy"] == expected


@pytest.mark.parametrize(
    "invalid",
    [
        [],
        {"judge.example.com": {}},
        {"judge.example.com": [{"transform": {"headers": {}}}]},
        {"judge.example.com": [{"transform": [{"headers": []}]}]},
        {
            "judge.example.com": [
                {
                    "transform": [
                        {"headers": {"Authorization": {"secret": "JUDGE_API_KEY"}}}
                    ]
                }
            ]
        },
        {"judge.example.com": [{"transform": [{"headers": {"Authorization": 42}}]}]},
        {
            "judge.example.com": [
                {"match": {"path": {"startsWith": 42}}, "transform": []}
            ]
        },
        {"judge.example.com": [{"match": {"method": "POST"}, "transform": []}]},
        {"judge.example.com": [{"match": {"method": [42]}, "transform": []}]},
        {"judge.example.com": [{"allow": True, "transform": []}]},
    ],
)
def test_reject_malformed_or_unknown_proxy_structure(invalid: object) -> None:
    with pytest.raises(ValidationError):
        HostedEnvironmentConfig.model_validate({"credential_proxy": invalid})


def _proxy_with_structural_value(field: str, value: str):
    match = {"path": {"startsWith": "/v1/"}, "method": ["POST"]}
    headers = {"Authorization": "Bearer token"}
    if field == "path":
        match["path"]["startsWith"] = value
    elif field == "method":
        match["method"] = ["POST", value, "get"]
    elif field == "header_name":
        headers = {value: "value"}
    elif field == "header_value":
        headers = {"Authorization": value}
    else:
        raise AssertionError(f"unknown structural field: {field}")
    return {
        "judge.example.com": [
            {"match": match, "transform": [{"headers": headers}]}
        ]
    }


@pytest.mark.parametrize("field", ["path", "method", "header_name", "header_value"])
@pytest.mark.parametrize(
    "control", ["\x00", "\n", "\r", "\t", "\x01", "\x7f", "\r\n"]
)
def test_reject_ascii_controls_in_structural_fields(field: str, control: str) -> None:
    proxy = _proxy_with_structural_value(field, control)
    with pytest.raises(ValidationError):
        HostedEnvironmentConfig.model_validate({"credential_proxy": proxy})


@pytest.mark.parametrize("field", ["path", "method"])
@pytest.mark.parametrize("blank", ["", " ", "   ", "\u2003"])
def test_reject_blank_path_and_method_entries(field: str, blank: str) -> None:
    proxy = _proxy_with_structural_value(field, blank)
    with pytest.raises(ValidationError):
        HostedEnvironmentConfig.model_validate({"credential_proxy": proxy})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("path", " /v1/%2e%2e/\u0080 "),
        ("method", " custom "),
        ("header_name", "x bad"),
        ("header_name", ""),
        ("header_value", "${unrecognized.reference}\u0080"),
        ("header_value", ""),
    ],
)
def test_structural_validation_preserves_hub_policy_values(
    field: str, value: str
) -> None:
    proxy = _proxy_with_structural_value(field, value)
    config = HostedEnvironmentConfig.model_validate({"credential_proxy": proxy})
    assert config.model_dump(mode="json")["credential_proxy"] == proxy


def test_multiple_secret_references_remain_declarative() -> None:
    template = "${USER_NAME}:${PASSWORD}; repeat=${PASSWORD}"
    config = HostedEnvironmentConfig(
        credential_proxy={
            "judge.example.com": [
                {"transform": [{"headers": {"Authorization": template}}]}
            ]
        }
    )
    assert (
        config.credential_proxy["judge.example.com"][0]
        .transform[0]
        .headers["Authorization"]
        == template
    )


@pytest.mark.parametrize("model", [HostedJobConfig, HostedTrialConfig])
def test_serialization_normalizes_references_without_interpolation(model, monkeypatch):
    monkeypatch.setenv("JUDGE_API_KEY", "never-serialize-a-real-key")
    template = "Basic ${JUDGE_API_KEY}:${  OTHER_KEY  }; literal=${not.valid}"
    proxy = {
        "judge.example.com": [{"transform": [{"headers": {"Authorization": template}}]}]
    }
    payload = {"environment": {"credential_proxy": proxy}}
    if model is HostedTrialConfig:
        payload.update(task={"path": "task"}, credential_mode="gateway")
    config = model.model_validate(payload)
    assert (
        config.environment.credential_proxy["judge.example.com"][0]
        .transform[0]
        .headers["Authorization"]
        == template
    )
    wire = config.model_dump(mode="json")["environment"]["credential_proxy"]
    assert (
        wire["judge.example.com"][0]["transform"][0]["headers"]["Authorization"]
        == "Basic ${ JUDGE_API_KEY }:${ OTHER_KEY }; literal=${not.valid}"
    )
    assert "never-serialize-a-real-key" not in config.model_dump_json()
    assert (
        proxy["judge.example.com"][0]["transform"][0]["headers"]["Authorization"]
        == template
    )
