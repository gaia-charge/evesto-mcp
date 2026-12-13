import pytest

from evesto_mcp.config import DEFAULT_BASE_URL, ConfigError, Settings

KEYS = {"LONGSHIP_TENANT_KEY": "tenant", "LONGSHIP_APPLICATION_KEY": "app"}


def test_both_api_keys_are_required():
    with pytest.raises(ConfigError, match="LONGSHIP_TENANT_KEY, LONGSHIP_APPLICATION_KEY"):
        Settings.from_env({})


def test_defaults():
    settings = Settings.from_env(KEYS)

    assert settings.tenant_key == "tenant"
    assert settings.application_key == "app"
    assert settings.base_url == DEFAULT_BASE_URL
    assert settings.auth_token is None
    assert settings.read_only is False
    assert settings.toolsets is None
    assert (settings.host, settings.port) == ("127.0.0.1", 8000)


def test_all_variables():
    settings = Settings.from_env(
        {
            **KEYS,
            "LONGSHIP_BASE_URL": "https://example.test",
            "MCP_AUTH_TOKEN": "tok",
            "MCP_READ_ONLY": "true",
            "MCP_TOOLSETS": "sessions, chargepoints,,",
            "MCP_HOST": "0.0.0.0",
            "MCP_PORT": "9000",
        }
    )

    assert settings.base_url == "https://example.test"
    assert settings.auth_token == "tok"
    assert settings.read_only is True
    assert settings.toolsets == frozenset({"sessions", "chargepoints"})
    assert (settings.host, settings.port) == ("0.0.0.0", 9000)


def test_bad_port():
    with pytest.raises(ConfigError, match="MCP_PORT"):
        Settings.from_env({**KEYS, "MCP_PORT": "http"})
