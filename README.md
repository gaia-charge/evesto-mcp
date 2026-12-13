# evesto-mcp

An MCP server for the [Longship](https://www.longship.io/) (EVesto) API. It sits on top of the
[`longship`](https://pypi.org/project/longship/) client library and turns each of its 106 endpoints
into a tool. 42 of them only read data. Tool names match the client's module names, so
`chargepoint_get`, `get_all_sessions_v2`, `send_remote_start_transaction_request` and so on.

## Running it

```bash
export LONGSHIP_TENANT_KEY=...        # Ocp-Apim-Subscription-Key
export LONGSHIP_APPLICATION_KEY=...   # x-api-key
export MCP_AUTH_TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
uv run evesto-mcp
```

That serves Streamable HTTP at `http://127.0.0.1:8000/mcp`. Requests without
`Authorization: Bearer $MCP_AUTH_TOKEN` get a 401, and the server won't start in HTTP mode
if the token isn't set.

If your MCP client launches the server itself, run `uv run evesto-mcp --transport stdio` instead.
No token is needed there because the client owns the process.

## Running it in Docker

```bash
cp .env.example .env   # then fill in the two keys and MCP_AUTH_TOKEN
docker compose up -d --build
```

Compose publishes the server on the host's loopback, so the address is the same
`http://127.0.0.1:8000/mcp`. Set `EVESTO_MCP_PORT` if you want a different host port.

Inside the container the server runs as a non-root user, and the filesystem is read-only. The
health check requests `/mcp` and treats the 401 it gets back as a sign of life. `.env` is listed in
`.dockerignore`, so your keys stay out of the image.

Without Compose:

```bash
docker build -t evesto-mcp .
docker run --rm -p 127.0.0.1:8000:8000 --env-file .env -e MCP_HOST=0.0.0.0 evesto-mcp
```

The `-e MCP_HOST=0.0.0.0` overrides any `MCP_HOST` in `.env`. Left at `127.0.0.1`, the server
would only listen inside the container and the port mapping would lead nowhere.

### Published image

`.github/workflows/image.yml` runs the tests and lint, then builds the image for `linux/amd64` and
`linux/arm64` and pushes it to the GitHub Container Registry as `ghcr.io/<owner>/<repo>`. It
authenticates with the workflow's own `GITHUB_TOKEN`, so there are no secrets to set up.

| Trigger | Tags pushed |
|---|---|
| push to `main` | `main`, `sha-<commit>` |
| tag `v1.2.3` | `1.2.3`, `1.2`, `latest`, `sha-<commit>` |
| pull request | none (the image is built, not pushed) |

So `latest` means the newest release, and nothing gets that tag until you push a `v*` tag:

```bash
git tag v0.1.0 && git push origin v0.1.0
```

To run the published image instead of building one, delete `build: .` from `compose.yaml` and set
`image: ghcr.io/<owner>/<repo>:latest`. GitHub may create the package as private on its first
push; check its visibility under the repository's Packages if others need to pull it.

## Configuration

| Variable | Required | Default | Meaning |
|---|---|---|---|
| `LONGSHIP_TENANT_KEY` | yes | | Tenant key, sent as `Ocp-Apim-Subscription-Key` |
| `LONGSHIP_APPLICATION_KEY` | yes | | Application key, sent as `x-api-key` |
| `MCP_AUTH_TOKEN` | for HTTP | | Bearer token MCP clients must send |
| `LONGSHIP_BASE_URL` | no | `https://api.longship.io` | API base URL |
| `MCP_HOST` / `MCP_PORT` | no | `127.0.0.1` / `8000` | Bind address (also `--host` / `--port`) |
| `MCP_READ_ONLY` | no | `false` | `true` exposes only `GET` endpoints |
| `MCP_TOOLSETS` | no | all | Comma-separated API groups to expose, e.g. `chargepoints,chargepoint_status,sessions` |

Binding to `127.0.0.1` also makes the MCP SDK turn on DNS-rebinding protection, which only accepts
`localhost` Host headers. For access from other machines, bind to `0.0.0.0` (the Docker image
already does) and put a reverse proxy with TLS in front. The bearer token shouldn't cross a network
as plain HTTP.

All 106 tool definitions add up to roughly 37k tokens of context, which is a lot to load into
every conversation. `MCP_TOOLSETS` and `MCP_READ_ONLY` are there to trim it. The groups:

| Toolset | Tools | Read-only |
|---|---|---|
| `cdrs` | 9 | 8 |
| `chargepoint_status` | 2 | 2 |
| `chargepointproducts` | 2 | 2 |
| `chargepoints` | 12 | 6 |
| `commands` | 20 | 0 |
| `configurationitems` | 1 | 1 |
| `localtokengroups` | 5 | 2 |
| `localtokengroupstoken` | 3 | 0 |
| `locations` | 8 | 3 |
| `mspreimbursement` | 1 | 0 |
| `organizationunits` | 6 | 2 |
| `products` | 5 | 2 |
| `reimbursement` | 4 | 3 |
| `reimbursementtariffs` | 6 | 2 |
| `sessions` | 5 | 3 |
| `tariffdistributions` | 6 | 2 |
| `tariffs` | 6 | 2 |
| `webhooks` | 5 | 2 |

## Connecting a client

Claude Code:

```bash
claude mcp add --transport http evesto http://127.0.0.1:8000/mcp --header "Authorization: Bearer $MCP_AUTH_TOKEN"
```

Claude Desktop, over stdio:

```json
{
  "mcpServers": {
    "evesto": {
      "command": "uv",
      "args": ["--directory", "/path/to/evesto-mcp", "run", "evesto-mcp", "--transport", "stdio"],
      "env": {
        "LONGSHIP_TENANT_KEY": "...",
        "LONGSHIP_APPLICATION_KEY": "..."
      }
    }
  }
}
```

## How the tools are built

Nothing is hand-written per endpoint. At startup, `src/evesto_mcp/tools.py` walks
`longship_api_client.api` and builds one tool per module.

Arguments come from each module's `_get_kwargs` signature, so enums, datetimes and defaults behave
the way the client expects. Passing `null` for an optional argument leaves the client's default out
of the request. Argument descriptions and request-body schemas come from
`src/evesto_mcp/longship_openapi.json`, the same OpenAPI document the client is generated from,
matched by `operationId`.

Request bodies go through the client's own model (`Model.from_dict`) before anything is sent, so a
missing required field fails locally instead of at the API. Path values are URL-encoded; otherwise a
charge point ID like `../webhooks` could send the call to a different endpoint.

Responses come back as the API's raw JSON. I skipped the generated parsers on purpose: they throw on
any enum value the spec doesn't list, and they break on the file-download endpoints. Anything over
100,000 characters gets truncated with a note to page or filter.

The `send_*` command tools return the `messageId` from the `Location` header. The charge point
answers asynchronously, so read its reply with `get_all_chargepointmessages`.

`GET` tools are annotated read-only. `PUT` and `DELETE` are marked destructive and idempotent.

## Updating to a new client version

1. `uv add longship@latest`
2. Copy the OpenAPI JSON the client was generated from to `src/evesto_mcp/longship_openapi.json`
3. `uv run pytest`

New endpoints show up as tools with no code changes. If an endpoint is missing from the JSON it
still works, just with a generic body schema and no argument descriptions.

## Development

```bash
uv sync
uv run pytest
uvx ruff check src tests
```
