import traceback

import pytest
from pydantic import ValidationError

from harbor.environments.capabilities import (
    EnvironmentCapabilities,
    EnvironmentResourceCapabilities,
)
from harbor.environments.options import EnvironmentOptions

INVALID_BOOLEANS = [1, 0, "true", "false", "private-token-example", None]
ALLOWLIST_ENTRY_FIELDS = (
    "network_allowlist_hostnames",
    "network_allowlist_wildcard_hostnames",
    "network_allowlist_ipv4_addresses",
    "network_allowlist_ipv6_addresses",
    "network_allowlist_ipv4_cidrs",
    "network_allowlist_ipv6_cidrs",
)


def assert_error_redacted(error: ValidationError) -> None:
    formatted = "".join(traceback.format_exception(error))
    assert "private-token-example" not in formatted
    assert "input_value=" not in formatted


@pytest.mark.parametrize("value", INVALID_BOOLEANS)
@pytest.mark.parametrize(
    ("model", "field"),
    [
        (model, field)
        for model in (EnvironmentCapabilities, EnvironmentResourceCapabilities)
        for field in model.model_fields
    ],
)
def test_capabilities_reject_non_booleans(model, field, value):
    with pytest.raises(ValidationError, match="valid boolean") as caught:
        model(**{field: value})
    assert caught.value.errors(include_input=False)[0]["loc"] == (field,)
    assert_error_redacted(caught.value)


@pytest.mark.parametrize("value", INVALID_BOOLEANS)
@pytest.mark.parametrize(
    ("field", "message"),
    [
        ("auto_mounting", "auto_mounting must be a boolean"),
        ("suppress_override_warnings", "valid boolean"),
    ],
)
def test_options_reject_non_booleans(field, message, value):
    with pytest.raises(ValidationError, match=message) as caught:
        EnvironmentOptions(**{field: value})
    assert caught.value.errors(include_input=False)[0]["loc"] == (field,)
    assert_error_redacted(caught.value)


@pytest.mark.parametrize("value", [False, True])
def test_options_preserve_valid_values_and_exclusion(value):
    options = EnvironmentOptions(auto_mounting=value, suppress_override_warnings=value)
    assert options.auto_mounting is value
    assert options.suppress_override_warnings is value
    assert options.model_dump() == {"auto_mounting": value}


def test_options_preserve_public_schema():
    schema = EnvironmentOptions.model_json_schema()
    assert schema["additionalProperties"] is False
    properties = schema["properties"]
    assert properties["auto_mounting"]["type"] == "boolean"
    assert properties["auto_mounting"]["default"] is False
    assert properties["suppress_override_warnings"]["type"] == "boolean"
    assert properties["suppress_override_warnings"]["default"] is False
    assert properties["suppress_override_warnings"]["deprecated"] is True
    assert EnvironmentOptions().model_dump() == {"auto_mounting": False}


@pytest.mark.parametrize("field", ALLOWLIST_ENTRY_FIELDS)
def test_explicitly_disabled_allowlist_rejects_enabled_entry_capability(field):
    with pytest.raises(
        ValidationError, match="network_allowlist is explicitly disabled"
    ) as caught:
        EnvironmentCapabilities(network_allowlist=False, **{field: True})
    assert_error_redacted(caught.value)


@pytest.mark.parametrize("field", ALLOWLIST_ENTRY_FIELDS)
def test_partial_allowlist_capabilities_preserve_independent_flags(field):
    partial = EnvironmentCapabilities(**{field: True})
    enabled = EnvironmentCapabilities(network_allowlist=True, **{field: True})
    assert partial.network_allowlist is False
    assert enabled.network_allowlist is True
    for entry_field in ALLOWLIST_ENTRY_FIELDS:
        assert getattr(partial, entry_field) is (entry_field == field)
        assert getattr(enabled, entry_field) is (entry_field == field)


@pytest.mark.parametrize("value", [False, True])
def test_full_allowlist_capabilities_accept_consistent_flags(value):
    capabilities = EnvironmentCapabilities(
        network_allowlist=value,
        **dict.fromkeys(ALLOWLIST_ENTRY_FIELDS, value),
    )
    assert capabilities.network_allowlist is value
    assert all(
        getattr(capabilities, field) is value for field in ALLOWLIST_ENTRY_FIELDS
    )


def test_allowlist_mode_does_not_imply_entry_type_support():
    capabilities = EnvironmentCapabilities(network_allowlist=True)
    assert capabilities.network_allowlist is True
    assert not any(getattr(capabilities, field) for field in ALLOWLIST_ENTRY_FIELDS)


def test_resource_capabilities_accept_boolean_values():
    capabilities = EnvironmentResourceCapabilities(cpu_limit=True, cpu_request=False)
    assert capabilities.cpu_limit is True
    assert capabilities.cpu_request is False
