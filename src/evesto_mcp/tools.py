"""Turns every endpoint module of `longship_api_client` into an MCP tool.

The generated client has one module per endpoint (`longship_api_client.api.<group>.<operation>`).
Each tool takes the same arguments as that module's request builder, `_get_kwargs`, and sends the
request through the client's own httpx client:

* argument types and defaults come from the `_get_kwargs` signature, so pydantic converts the
  caller's JSON into the enums, datetimes and models the client expects;
* argument descriptions and request-body schemas come from the OpenAPI document the client was
  generated from (`longship_openapi.json`), matched by operationId;
* the response is returned as the raw JSON text, not parsed into the client's models, because the
  generated parsers reject values the spec does not list and mis-handle the file endpoints.
"""

import base64
import importlib
import inspect
import json
import pkgutil
import re
import types
import typing
from collections.abc import Callable
from dataclasses import dataclass
from importlib import resources
from typing import Annotated, Any
from urllib.parse import parse_qs, quote, urlsplit

import httpx
import longship_api_client.api
from longship_api_client import Client
from longship_api_client.types import UNSET, Unset
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.tools import Tool
from mcp_types import ToolAnnotations
from pydantic import Field

MAX_RESPONSE_CHARS = 100_000
"""Longer responses are cut so one call cannot flood the model's context."""

_SPEC_RESOURCE = "longship_openapi.json"
_METHOD_RE = re.compile(r'"method":\s*"(\w+)"')
_SCHEMA_REF_PREFIX = "#/components/schemas/"


def snake_case(name: str) -> str:
    """`GetFileFull-Download-Cdrs` -> `get_file_full_download_cdrs`, the generator's module naming."""
    name = re.sub(r"[^a-zA-Z0-9]+", "_", name)
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return name.lower().strip("_")


@dataclass(frozen=True)
class Operation:
    name: str
    """Module name, used as the tool name (e.g. `chargepoint_get`)."""
    group: str
    """API group, the module's package (e.g. `chargepoints`)."""
    method: str
    module: types.ModuleType

    @property
    def read_only(self) -> bool:
        return self.method == "get"


def discover_operations() -> list[Operation]:
    operations = []
    for group in pkgutil.iter_modules(longship_api_client.api.__path__):
        package = importlib.import_module(f"{longship_api_client.api.__name__}.{group.name}")
        for endpoint in pkgutil.iter_modules(package.__path__):
            module = importlib.import_module(f"{package.__name__}.{endpoint.name}")
            match = _METHOD_RE.search(inspect.getsource(module._get_kwargs))
            if match is None:
                raise RuntimeError(f"Cannot find the HTTP method of {module.__name__}")
            operations.append(
                Operation(name=endpoint.name, group=group.name, method=match.group(1).lower(), module=module)
            )
    return sorted(operations, key=lambda op: (op.group, op.name))


# --- OpenAPI document --------------------------------------------------------------------------


class Spec:
    """The parts of the OpenAPI document used to describe tools."""

    def __init__(self, document: dict[str, Any]) -> None:
        self._schemas: dict[str, Any] = document.get("components", {}).get("schemas", {})
        self._operations: dict[str, dict[str, Any]] = {}
        for path_item in document.get("paths", {}).values():
            for operation in path_item.values():
                if isinstance(operation, dict) and "operationId" in operation:
                    self._operations[snake_case(operation["operationId"])] = operation

    @classmethod
    def load(cls) -> "Spec":
        text = resources.files(__package__).joinpath(_SPEC_RESOURCE).read_text(encoding="utf-8")
        return cls(json.loads(text))

    def parameter_descriptions(self, name: str) -> dict[str, str]:
        """Descriptions keyed by snake_case parameter name, which is how the client names them."""
        operation = self._operations.get(name, {})
        return {
            snake_case(p["name"]): p["description"] for p in operation.get("parameters", []) if p.get("description")
        }

    def body_schema(self, name: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """The JSON request-body schema and the component schemas it refers to, as `$defs`."""
        operation = self._operations.get(name, {})
        schema = operation.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
        if schema is None:
            return None
        defs: dict[str, Any] = {}
        self._collect_refs(schema, defs)
        description = operation["requestBody"].get("description")
        converted = _to_json_schema(schema)
        if description:
            converted = {**converted, "description": description}
        return converted, {key: _to_json_schema(value) for key, value in defs.items()}

    def _collect_refs(self, node: Any, defs: dict[str, Any]) -> None:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith(_SCHEMA_REF_PREFIX):
                key = ref.removeprefix(_SCHEMA_REF_PREFIX)
                if key not in defs and key in self._schemas:
                    defs[key] = self._schemas[key]
                    self._collect_refs(self._schemas[key], defs)
            for value in node.values():
                self._collect_refs(value, defs)
        elif isinstance(node, list):
            for value in node:
                self._collect_refs(value, defs)


def _to_json_schema(node: Any) -> Any:
    """OpenAPI 3.0 schema -> JSON Schema: `$defs` refs, `nullable` as a null type, no `example`."""
    if isinstance(node, list):
        return [_to_json_schema(value) for value in node]
    if not isinstance(node, dict):
        return node
    result = {key: _to_json_schema(value) for key, value in node.items() if key not in {"nullable", "example"}}
    if isinstance(result.get("$ref"), str):
        result["$ref"] = "#/$defs/" + result["$ref"].removeprefix(_SCHEMA_REF_PREFIX)
    if node.get("nullable") is True:
        if isinstance(result.get("type"), str):
            result["type"] = [result["type"], "null"]
        if isinstance(result.get("enum"), list) and None not in result["enum"]:
            result["enum"] = [*result["enum"], None]
    return result


# --- Tool construction -------------------------------------------------------------------------


def _strip_unset(annotation: Any) -> tuple[Any, bool]:
    """`X | Unset` -> (`X`, True); anything else -> (annotation, False)."""
    args = typing.get_args(annotation)
    if typing.get_origin(annotation) in (typing.Union, types.UnionType) and Unset in args:
        rest = [arg for arg in args if arg is not Unset]
        return (rest[0] if len(rest) == 1 else typing.Union[tuple(rest)]), True  # noqa: UP007
    return annotation, False


def _is_model(annotation: Any) -> bool:
    return inspect.isclass(annotation) and hasattr(annotation, "from_dict") and hasattr(annotation, "to_dict")


@dataclass(frozen=True)
class _Argument:
    name: str
    is_path: bool
    model: type | None
    """The client model a JSON object is converted to (only for `body`)."""


def _tool_description(operation: Operation) -> str:
    doc = inspect.getdoc(operation.module.asyncio_detailed) or ""
    text = doc.split("\nArgs:")[0].split("\nRaises:")[0].strip()
    text = re.sub(r"\n{3,}", "\n\n", text) or operation.name.replace("_", " ").capitalize()
    return f"{text}\n\n[{operation.method.upper()} · {operation.group}]"


def build_tool(
    operation: Operation,
    spec: Spec,
    get_client: Callable[[], Client],
) -> Tool:
    descriptions = spec.parameter_descriptions(operation.name)
    signature = inspect.signature(operation.module._get_kwargs, eval_str=True)

    parameters: list[inspect.Parameter] = []
    arguments: list[_Argument] = []
    for param in signature.parameters.values():
        annotation, optional = _strip_unset(param.annotation)
        model = annotation if _is_model(annotation) else None
        if model is not None:
            annotation = dict[str, Any]

        # A client default (e.g. `GetAllLocationsOrderBy.NAME`) stays the tool default; UNSET becomes None.
        default: Any = None if param.default is UNSET else param.default
        if optional:
            # None lets the caller leave out a parameter that has a client default.
            annotation = annotation | None

        field = Field(description=descriptions.get(param.name.rstrip("_")))
        parameters.append(
            inspect.Parameter(
                param.name,
                inspect.Parameter.KEYWORD_ONLY,
                annotation=Annotated[annotation, field],
                default=default,
            )
        )
        arguments.append(
            _Argument(
                name=param.name,
                is_path=param.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD,
                model=model,
            )
        )

    async def call(**kwargs: Any) -> str:
        return await _call(operation, arguments, get_client(), kwargs)

    call.__signature__ = inspect.Signature(parameters, return_annotation=str)  # type: ignore[attr-defined]
    call.__name__ = operation.name

    tool = Tool.from_function(
        call,
        name=operation.name,
        title=operation.name.replace("_", " ").capitalize(),
        description=_tool_description(operation),
        annotations=ToolAnnotations(
            read_only_hint=operation.read_only,
            destructive_hint=None if operation.read_only else operation.method in {"delete", "put"},
            idempotent_hint=operation.method in {"get", "put", "delete"},
            open_world_hint=True,
        ),
        structured_output=False,
    )

    body = spec.body_schema(operation.name)
    if body is not None and "body" in tool.parameters.get("properties", {}):
        body_schema, defs = body
        tool.parameters["properties"]["body"] = body_schema
        tool.parameters.setdefault("$defs", {}).update(defs)
    return tool


async def _call(operation: Operation, arguments: list[_Argument], client: Client, kwargs: dict[str, Any]) -> str:
    call_kwargs: dict[str, Any] = {}
    for argument in arguments:
        value = kwargs.get(argument.name)
        if value is None:
            value = UNSET
        elif argument.model is not None:
            try:
                value = argument.model.from_dict(value)
            except (KeyError, TypeError, ValueError) as exc:
                raise ToolError(f"Invalid {argument.name}: {type(exc).__name__}: {exc}") from exc
        elif argument.is_path:
            # The client puts path values into the URL as they are; encode them so a value cannot
            # change which endpoint is called.
            value = quote(str(value), safe="")
        call_kwargs[argument.name] = value

    request = operation.module._get_kwargs(**call_kwargs)
    try:
        response = await client.get_async_httpx_client().request(**request)
    except httpx.HTTPError as exc:
        raise ToolError(f"Request to Longship failed: {type(exc).__name__}: {exc}") from exc
    return format_response(response)


def format_response(response: httpx.Response) -> str:
    if response.is_error:
        detail = response.text[:4000] if response.content else "(empty body)"
        raise ToolError(f"Longship API returned {response.status_code} {response.reason_phrase}: {detail}")

    if not response.content:
        result: dict[str, Any] = {"status": response.status_code}
        location = response.headers.get("location")
        if location:
            result["location"] = location
            message_id = parse_qs(urlsplit(location).query).get("messageId")
            if message_id:
                result["messageId"] = message_id[0]
                result["note"] = (
                    "The charge point answers asynchronously. Fetch its reply with get_all_chargepointmessages "
                    "(id = the charge point id, message_id = this messageId, response_only = true)."
                )
        return json.dumps(result)

    content_type = response.headers.get("content-type", "")
    try:
        text = response.content.decode(response.encoding or "utf-8")
    except UnicodeDecodeError:
        text = json.dumps(
            {
                "status": response.status_code,
                "content_type": content_type,
                "content_base64": base64.b64encode(response.content).decode(),
            }
        )

    if len(text) > MAX_RESPONSE_CHARS:
        text = (
            text[:MAX_RESPONSE_CHARS]
            + f"\n\n[Truncated: the response has {len(text)} characters. Narrow it with skip/take or filters.]"
        )
    return text


def build_tools(
    get_client: Callable[[], Client],
    *,
    read_only: bool = False,
    toolsets: frozenset[str] | None = None,
    spec: Spec | None = None,
) -> list[Tool]:
    operations = discover_operations()
    if toolsets is not None:
        unknown = toolsets - {op.group for op in operations}
        if unknown:
            known = ", ".join(sorted({op.group for op in operations}))
            raise ValueError(f"Unknown toolset(s): {', '.join(sorted(unknown))}. Known toolsets: {known}")
    spec = spec or Spec.load()
    return [
        build_tool(op, spec, get_client)
        for op in operations
        if (not read_only or op.read_only) and (toolsets is None or op.group in toolsets)
    ]


def toolset_names() -> list[str]:
    return sorted({op.group for op in discover_operations()})
