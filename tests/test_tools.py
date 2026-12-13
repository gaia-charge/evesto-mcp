import dataclasses
import json

import httpx
import pytest
import respx
from mcp import Client

from evesto_mcp.server import build_server
from evesto_mcp.tools import build_tools, discover_operations

from .conftest import BASE_URL


def _tools(**kwargs):
    return {tool.name: tool for tool in build_tools(lambda: None, **kwargs)}


def test_every_client_endpoint_becomes_a_tool():
    tools = _tools()
    operations = discover_operations()

    assert len(operations) > 100
    assert set(tools) == {op.name for op in operations}
    assert {"chargepoint_get", "get_all_sessions_v2", "send_reset_request", "webhook_delete"} <= set(tools)


def test_read_only_exposes_only_get_endpoints():
    tools = _tools(read_only=True)

    assert tools
    assert all(tool.annotations.read_only_hint for tool in tools.values())
    assert "chargepoint_get" in tools
    assert not any(name.startswith("send_") or name.endswith("_delete") for name in tools)


def test_toolsets_limit_the_api_groups():
    tools = _tools(toolsets=frozenset({"sessions", "chargepoint_status"}))

    assert "session_get" in tools
    assert "chargepoint_status_get" in tools
    assert "chargepoint_get" not in tools


def test_unknown_toolset_is_rejected():
    with pytest.raises(ValueError, match="Unknown toolset"):
        _tools(toolsets=frozenset({"chargepoints", "nope"}))


def test_annotations_follow_the_http_method():
    tools = _tools()

    assert tools["chargepoint_get"].annotations.read_only_hint is True
    assert tools["chargepoint_delete"].annotations.destructive_hint is True
    assert tools["chargepoint_delete"].annotations.idempotent_hint is True
    assert tools["send_reset_request"].annotations.read_only_hint is False


def test_parameter_descriptions_and_defaults_come_from_spec_and_client():
    params = _tools()["get_all_locations"].parameters

    assert params["properties"]["take"]["description"].startswith("Take a number of resources")
    # The client's own default is kept and shown as the enum's wire value.
    assert params["properties"]["order_by"]["default"] == "name"
    assert "required" not in params


def test_body_schema_comes_from_spec():
    params = _tools()["send_remote_start_transaction_request"].parameters

    assert params["required"] == ["id", "body"]
    assert params["properties"]["body"]["$ref"] == "#/$defs/remoteStartTransactionRequest"
    body = params["$defs"]["remoteStartTransactionRequest"]
    assert body["required"] == ["idTag"]
    assert set(body["properties"]) == {"idTag", "connectorId", "chargingProfile"}
    # Nested refs are carried along too.
    assert "chargingSchedule" in params["$defs"]


# --- Calls -------------------------------------------------------------------------------------


@pytest.fixture
def server(settings):
    return build_server(settings)


@pytest.fixture
def api():
    with respx.mock(base_url=BASE_URL, assert_all_called=False) as mock:
        yield mock


async def _call(server, name, arguments):
    async with Client(server) as client:
        return await client.call_tool(name, arguments)


async def test_get_sends_both_api_keys_and_returns_the_raw_json(server, api):
    # An enum value the generated client does not know: parsing into its models would fail.
    payload = {"id": "CP-1", "connectivityStatus": "SomethingNew", "extra": [1, 2]}
    route = api.get("/v1/chargepoint/CP-1/status").respond(json=payload)

    result = await _call(server, "chargepoint_status_get", {"id": "CP-1"})

    assert not result.is_error
    assert json.loads(result.content[0].text) == payload
    request = route.calls.last.request
    assert request.headers["Ocp-Apim-Subscription-Key"] == "tenant-key"
    assert request.headers["x-api-key"] == "application-key"


async def test_query_parameters_use_wire_names_and_skip_unset_values(server, api):
    route = api.get("/v1/locations").respond(json=[])

    result = await _call(server, "get_all_locations", {"take": 5, "order_by": "address", "accesstype": None})

    assert not result.is_error
    params = route.calls.last.request.url.params
    assert params["take"] == "5"
    assert params["orderBy"] == "address"
    assert params["chargerpowertype"] == "ac"  # client default
    assert "skip" not in params
    assert "accesstype" not in params  # explicit null leaves the client default out


async def test_path_parameters_are_url_encoded(server, api):
    route = api.get(url__regex=r".*").respond(json={})

    await _call(server, "chargepoint_get", {"id": "../webhooks/x?y"})

    assert route.calls.last.request.url.raw_path == b"/v1/chargepoints/..%2Fwebhooks%2Fx%3Fy"


async def test_command_sends_body_and_returns_message_id(server, api):
    route = api.post("/v1/chargepoints/CP-1/remotestart").respond(
        202, headers={"Location": f"{BASE_URL}/v1/chargepoints/CP-1/messages?messageId=abc-123"}
    )

    result = await _call(
        server,
        "send_remote_start_transaction_request",
        {"id": "CP-1", "body": {"idTag": "TAG1", "connectorId": 2}},
    )

    assert not result.is_error
    assert json.loads(route.calls.last.request.content) == {"idTag": "TAG1", "connectorId": 2}
    data = json.loads(result.content[0].text)
    assert data["status"] == 202
    assert data["messageId"] == "abc-123"


async def test_invalid_body_is_reported_without_calling_the_api(server, api):
    route = api.post(url__regex=r".*").respond(202)

    result = await _call(server, "send_remote_start_transaction_request", {"id": "CP-1", "body": {"connectorId": 2}})

    assert result.is_error
    assert "idTag" in result.content[0].text
    assert not route.called


async def test_api_errors_become_tool_errors(server, api):
    api.get("/v1/sessions/nope").respond(404, json={"message": "Session not found"})

    result = await _call(server, "session_get", {"id": "nope"})

    assert result.is_error
    assert "404" in result.content[0].text
    assert "Session not found" in result.content[0].text


async def test_network_errors_become_tool_errors(server, api):
    api.get("/v1/sessions/x").mock(side_effect=httpx.ConnectTimeout("timed out"))

    result = await _call(server, "session_get", {"id": "x"})

    assert result.is_error
    assert "ConnectTimeout" in result.content[0].text


async def test_read_only_server_does_not_offer_write_tools(settings):
    server = build_server(dataclasses.replace(settings, read_only=True))

    async with Client(server) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}

    assert "chargepoint_get" in names
    assert "send_reset_request" not in names
