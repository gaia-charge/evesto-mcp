"""Settings read from the environment."""

import os
from collections.abc import Mapping
from dataclasses import dataclass

DEFAULT_BASE_URL = "https://api.longship.io"


class ConfigError(ValueError):
    """Raised when the environment does not hold a usable configuration."""


def _flag(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    tenant_key: str
    """Sent as `Ocp-Apim-Subscription-Key` (the spec's `tenantKey`)."""
    application_key: str
    """Sent as `x-api-key` (the spec's `applicationKey`)."""
    base_url: str = DEFAULT_BASE_URL
    auth_token: str | None = None
    """Bearer token MCP clients must send on the HTTP transport."""
    read_only: bool = False
    toolsets: frozenset[str] | None = None
    """API groups to expose (e.g. `chargepoints`, `sessions`); None exposes all of them."""
    host: str = "127.0.0.1"
    port: int = 8000

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env

        missing = [name for name in ("LONGSHIP_TENANT_KEY", "LONGSHIP_APPLICATION_KEY") if not env.get(name)]
        if missing:
            raise ConfigError(f"Missing required environment variable(s): {', '.join(missing)}")

        toolsets_raw = env.get("MCP_TOOLSETS", "").strip()
        toolsets = frozenset(t.strip() for t in toolsets_raw.split(",") if t.strip()) or None

        port_raw = env.get("MCP_PORT", "8000")
        try:
            port = int(port_raw)
        except ValueError:
            raise ConfigError(f"MCP_PORT must be an integer, got {port_raw!r}") from None

        return cls(
            tenant_key=env["LONGSHIP_TENANT_KEY"],
            application_key=env["LONGSHIP_APPLICATION_KEY"],
            base_url=env.get("LONGSHIP_BASE_URL") or DEFAULT_BASE_URL,
            auth_token=env.get("MCP_AUTH_TOKEN") or None,
            read_only=_flag(env.get("MCP_READ_ONLY")),
            toolsets=toolsets,
            host=env.get("MCP_HOST") or "127.0.0.1",
            port=port,
        )
