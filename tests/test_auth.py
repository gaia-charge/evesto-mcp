import dataclasses

import pytest
from starlette.testclient import TestClient

from evesto_mcp.config import ConfigError
from evesto_mcp.server import build_http_app

INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture
def http(settings):
    with TestClient(build_http_app(settings), base_url="http://127.0.0.1:8000") as client:
        yield client


@pytest.mark.parametrize(
    "authorization",
    [None, "Bearer wrong-token", "Basic s3cret-token", "s3cret-token", "Bearer ", "Bearer s3cret-token-and-more"],
)
def test_requests_without_the_right_token_are_rejected(http, authorization):
    headers = dict(MCP_HEADERS)
    if authorization is not None:
        headers["Authorization"] = authorization

    response = http.post("/mcp", json=INITIALIZE, headers=headers)

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"].startswith("Bearer")


def test_requests_with_the_token_reach_the_mcp_server(http):
    response = http.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, "Authorization": "Bearer s3cret-token"})

    assert response.status_code == 200
    assert "evesto-mcp" in response.text


def test_bearer_scheme_is_case_insensitive(http):
    response = http.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, "Authorization": "bearer s3cret-token"})

    assert response.status_code == 200


def test_http_app_refuses_to_start_without_a_token(settings):
    with pytest.raises(ConfigError, match="MCP_AUTH_TOKEN"):
        build_http_app(dataclasses.replace(settings, auth_token=None))
