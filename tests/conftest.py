import pytest

from evesto_mcp.config import Settings

BASE_URL = "https://api.longship.test"


@pytest.fixture
def settings() -> Settings:
    return Settings(
        tenant_key="tenant-key",
        application_key="application-key",
        base_url=BASE_URL,
        auth_token="s3cret-token",
    )
