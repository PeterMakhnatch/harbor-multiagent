import pytest
from pydantic import ValidationError

from harbor.models.asp import (
    ASPConfig,
    ASPConnection,
    ASPIdentityEnv,
    ASPIdentityFile,
)

INVALID_TEXT = ["", " ", "\x00", "bad\nvalue", "bad\x7fvalue", "bad\u0085value"]


def asp_config(**overrides):
    value = {
        "version": "0",
        "transport": "ssh",
        "connection": {"host": "example.com"},
    }
    value.update(overrides)
    return value


@pytest.mark.parametrize("value", ["", " "])
def test_host_rejects_blank_text(value):
    with pytest.raises(ValidationError):
        ASPConnection(host=value)


@pytest.mark.parametrize("field", ["user", "host_key"])
@pytest.mark.parametrize("value", INVALID_TEXT)
def test_connection_rejects_blank_nul_and_control_text(field, value):
    connection = {"host": "example.com", field: value}

    with pytest.raises(ValidationError):
        ASPConnection.model_validate(connection)


@pytest.mark.parametrize(
    ("model", "field"),
    [(ASPIdentityFile, "file"), (ASPIdentityEnv, "env")],
)
@pytest.mark.parametrize("value", INVALID_TEXT)
def test_identity_rejects_blank_nul_and_control_text(model, field, value):
    with pytest.raises(ValidationError):
        model(**{field: value})


@pytest.mark.parametrize("value", INVALID_TEXT)
def test_schema_url_rejects_blank_nul_and_control_text(value):
    with pytest.raises(ValidationError):
        ASPConfig.model_validate(asp_config(**{"$schema": value}))


@pytest.mark.parametrize(
    "value",
    ["", " ", "/\x00", "/workspace\nother", "/workspace\x7f", "/workspace\u0085"],
)
def test_workspace_rejects_blank_nul_and_control_text(value):
    with pytest.raises(ValidationError):
        ASPConfig.model_validate(asp_config(workspace=value))


@pytest.mark.parametrize(
    "port",
    [True, False, 1.0, 22.0, float("nan"), float("inf"), float("-inf"), 0, -1, 65536],
)
def test_connection_rejects_invalid_ports(port):
    with pytest.raises(ValidationError):
        ASPConnection(host="example.com", port=port)


@pytest.mark.parametrize("port", [1, 22, 65535])
def test_connection_accepts_port_boundaries(port):
    connection = ASPConnection(host="example.com", port=port)

    assert connection.port == port


def test_config_accepts_valid_text_and_preserves_defaults():
    config = ASPConfig.model_validate(
        asp_config(
            **{
                "$schema": "https://example.com/asp.schema.json",
                "connection": {
                    "host": "example.com",
                    "user": "agent",
                    "identity": {"file": "/keys/identity"},
                    "host_key": "ssh-ed25519 AAAA",
                },
            }
        )
    )

    assert config.workspace == "/"
    assert config.connection.port == 22
    assert config.schema_url == "https://example.com/asp.schema.json"
