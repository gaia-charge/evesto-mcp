"""MCP server exposing the Longship (EVesto) API."""

import argparse
import dataclasses
import logging
import sys

import httpx
from longship_api_client import Client
from mcp.server.mcpserver import MCPServer
from starlette.types import ASGIApp

from .auth import BearerAuthMiddleware
from .config import ConfigError, Settings
from .tools import build_tools

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT = httpx.Timeout(30.0, connect=10.0)

INSTRUCTIONS = """\
Tools for the Longship EV charging back office (EVesto API). Each tool is one API endpoint.

- Charge points, their status, locations, sessions, CDRs (charge detail records), tariffs, \
products, organization units, local token groups and webhooks can be listed and read.
- List tools page with `skip`/`take` (`take` is at most 1000); prefer the `_v2` list tools, \
the v1 ones are deprecated.
- `send_*` tools send an OCPP command to a charge point. They return a `messageId`; the charge \
point's reply is read later with `get_all_chargepointmessages`.
- Write and command tools change real infrastructure: confirm with the user before calling them.
"""


def make_client(settings: Settings) -> Client:
    return Client(base_url=settings.base_url, timeout=REQUEST_TIMEOUT).with_headers(
        {
            "Ocp-Apim-Subscription-Key": settings.tenant_key,
            "x-api-key": settings.application_key,
        }
    )


def build_server(settings: Settings, client: Client | None = None) -> MCPServer:
    client = client or make_client(settings)
    tools = build_tools(lambda: client, read_only=settings.read_only, toolsets=settings.toolsets)
    logger.info("Registered %d Longship tools", len(tools))
    return MCPServer(name="evesto-mcp", instructions=INSTRUCTIONS, tools=tools)


def build_http_app(settings: Settings, server: MCPServer | None = None) -> ASGIApp:
    if not settings.auth_token:
        raise ConfigError("MCP_AUTH_TOKEN must be set to serve over HTTP")
    server = server or build_server(settings)
    app = server.streamable_http_app(host=settings.host)
    return BearerAuthMiddleware(app, settings.auth_token)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="evesto-mcp", description=__doc__)
    parser.add_argument(
        "--transport",
        choices=["http", "stdio"],
        default="http",
        help="http (Streamable HTTP at /mcp, needs MCP_AUTH_TOKEN) or stdio (default: http)",
    )
    parser.add_argument("--host", help="HTTP bind address (default: MCP_HOST or 127.0.0.1)")
    parser.add_argument("--port", type=int, help="HTTP port (default: MCP_PORT or 8000)")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    try:
        settings = Settings.from_env()
        settings = dataclasses.replace(settings, host=args.host or settings.host, port=args.port or settings.port)
        server = build_server(settings)
        app = build_http_app(settings, server) if args.transport == "http" else None
    except (ConfigError, ValueError) as exc:
        print(f"evesto-mcp: {exc}", file=sys.stderr)
        raise SystemExit(2) from None

    if app is None:
        server.run("stdio")
        return

    import uvicorn

    uvicorn.run(app, host=settings.host, port=settings.port)
