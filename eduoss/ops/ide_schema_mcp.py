"""Database-agnostic, metadata-only stdio MCP server for VSCodium/Twinny (`discover_schema`)."""

from __future__ import annotations

import argparse
import json
import sys
from typing import IO, Literal

from pydantic import ValidationError

from eduoss.contracts.schema_discovery import (
    DescribeSchemaInput,
    DiscoverSchemaInput,
    ListDatasetsInput,
    SchemaDiscoveryConfig,
)
from eduoss.core.schema_discovery import (
    build_schema_discovery_config_from_env,
    describe_dataset,
    discover_datasets_with_meta,
)

MCP_PROTOCOL_VERSION = "2025-06-18"
McpSurfaceMode = Literal["single", "split"]


def build_mcp_tools(mode: McpSurfaceMode = "single") -> list[dict[str, object]]:
    """Return MCP `tools/list` specs sized under Twinny's 200-char description limit.

    Args:
        mode: Surface mode (``"single"`` for 1 tool, ``"split"`` for 2 tools).

    Returns:
        List of MCP tool specification dictionaries.
    """
    # Return single combined discover_schema tool when operating in single mode.
    if mode == "single":
        return [
            {
                "name": "discover_schema",
                # Keep tool description under Twinny's 200-char truncation cap.
                "description": "Inspect read-only DuckDB tables or Parquet file schemas. Omit target to list datasets; pass target for columns and types.",
                "inputSchema": {
                    "type": "object",
                    # Expose optional target and substring filter parameters.
                    "properties": {
                        "target": {
                            "type": "string",
                            "description": "DuckDB schema.table or Parquet path to inspect.",
                        # Continue build_mcp_tools step cleanly.
                        },
                        # Filter supports substring matching across table and file names.
                        "filter": {
                            "type": "string",
                            "description": "Optional substring filter when listing datasets.",
                        },
                    # Continue build_mcp_tools step cleanly.
                    },
                },
            }
        ]
    # Otherwise expose explicit split list_datasets and describe_schema tools.
    return [
        {
            "name": "list_datasets",
            "description": "List visible read-only DuckDB relations and Parquet files.",
            # Accept optional filter string and source kind enum.
            "inputSchema": {
                "type": "object",
                "properties": {
                    "filter": {
                        # Continue build_mcp_tools step cleanly.
                        "type": "string",
                        "description": "Optional substring filter on dataset name.",
                    },
                    # Restrict source enum to duckdb or parquet.
                    "source": {
                        "type": "string",
                        "enum": ["duckdb", "parquet"],
                        "description": "Optional source kind filter.",
                    # Continue build_mcp_tools step cleanly.
                    },
                },
            },
        },
        # Second tool requires an explicit dataset or Parquet target.
        {
            "name": "describe_schema",
            "description": "Return column names and types for one DuckDB table or Parquet file.",
            # Define required target parameter schema.
            "inputSchema": {
                "type": "object",
                "properties": {
                    "target": {
                        # Continue build_mcp_tools step cleanly.
                        "type": "string",
                        "description": "DuckDB schema.table or Parquet path.",
                    }
                },
                "required": ["target"],
            # Continue build_mcp_tools step cleanly.
            },
        },
    ]


def _compact_payload(obj: object) -> object:
    """Recursively drop empty strings and None values to minimize LLM KV-cache tokens.

    Args:
        obj: Arbitrary JSON-serializable object.

    Returns:
        Compacted structure preserving ints, booleans, and non-empty strings.
    """
    # Strip None and empty string keys recursively while keeping false/0 scalars.
    if isinstance(obj, dict):
        return {k: _compact_payload(v) for k, v in obj.items() if v is not None and v != ""}
    if isinstance(obj, list):
        return [_compact_payload(item) for item in obj]
    # Continue _compact_payload step cleanly.
    return obj


def _text_result(payload: object, *, is_error: bool = False) -> dict[str, object]:
    """Format a standard MCP tool call response using compact JSON to save prompt tokens."""
    text = payload if isinstance(payload, str) else json.dumps(_compact_payload(payload), separators=(",", ":"))
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _matches_parquet_root_folder(config: SchemaDiscoveryConfig, target: str) -> bool:
    """Return True when `target` names a configured Parquet root folder (for example `'exports'`).

    Args:
        config: Active ``SchemaDiscoveryConfig``.
        target: Candidate folder name passed as ``target``.

    Returns:
        ``True`` if ``target`` matches a configured Parquet discovery root directory name.
    """
    norm = target.strip().strip("/\\").lower()
    if not norm:
        return False
    return any(root.name.lower() == norm or root.parent.name.lower() == norm for root in config.parquet_roots)


def execute_mcp_tool(
    config: SchemaDiscoveryConfig,
    tool_name: str,
    arguments: object,
    *,
    mode: McpSurfaceMode = "single",
) -> dict[str, object]:
    """Execute one validated metadata-only schema discovery tool call.

    Args:
        config: Confined ``SchemaDiscoveryConfig`` instance.
        tool_name: Requested MCP tool name.
        arguments: Raw JSON argument payload from JSON-RPC request.
        mode: Surface mode (``"single"`` or ``"split"``).

    Returns:
        MCP ``tools/call`` result dict with ``content`` and ``isError``.
    """
    # Validate inputs via Pydantic v2 and dispatch to single or split metadata functions.
    raw_args = arguments if isinstance(arguments, dict) else {}
    try:
        if mode == "single" and tool_name == "discover_schema":
            parsed = DiscoverSchemaInput.model_validate(raw_args)
            # Treat bare folder names like "exports" as Parquet dataset listing.
            if parsed.target and _matches_parquet_root_folder(config, parsed.target):
                return _text_result(discover_datasets_with_meta(config, source_kind="parquet").model_dump(mode="json"))
            if parsed.target:
                return _text_result(describe_dataset(config, parsed.target).model_dump(mode="json"))
            # Continue execute_mcp_tool step cleanly.
            return _text_result(discover_datasets_with_meta(config, filter_text=parsed.filter).model_dump(mode="json"))
        # Handle split-mode list_datasets and describe_schema tool invocations.
        if mode == "split" and tool_name == "list_datasets":
            parsed_l = ListDatasetsInput.model_validate(raw_args)
            return _text_result(
                # List datasets narrowed by optional filter and source kind.
                discover_datasets_with_meta(
                    config,
                    filter_text=parsed_l.filter,
                    source_kind=parsed_l.source,
                # Continue execute_mcp_tool step cleanly.
                ).model_dump(mode="json")
            )
        # Validate required target for split-mode describe_schema calls.
        if mode == "split" and tool_name == "describe_schema":
            parsed_d = DescribeSchemaInput.model_validate(raw_args)
            return _text_result(describe_dataset(config, parsed_d.target).model_dump(mode="json"))
        return _text_result(f"Unknown tool {tool_name!r} for mode {mode!r}.", is_error=True)
    # Surface confinement or validation errors cleanly without terminating the stdio loop.
    except (ValidationError, PermissionError, FileNotFoundError, ValueError) as exc:
        return _text_result(str(exc), is_error=True)


def handle_jsonrpc_message(
    message: dict[str, object],
    config: SchemaDiscoveryConfig,
    *,
    mode: McpSurfaceMode = "single",
) -> dict[str, object] | None:
    """Process one parsed JSON-RPC 2.0 MCP message and return an optional response dict.

    Args:
        message: Parsed JSON-RPC 2.0 payload.
        config: Active ``SchemaDiscoveryConfig``.
        mode: Surface mode (``"single"`` or ``"split"``).

    Returns:
        JSON-RPC 2.0 response dict, or ``None`` for notifications.
    """
    method = str(message.get("method") or "")
    msg_id = message.get("id")
    raw_params = message.get("params")
    params: dict[str, object] = raw_params if isinstance(raw_params, dict) else {}

    # Notifications carry no id and must not produce a JSON-RPC reply.
    if msg_id is None:
        return None
    # Respond to initialize handshake with supported MCP protocol version and tool capability.
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            # Continue handle_jsonrpc_message step cleanly.
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                # Advertise tools capability without resources/prompts overhead.
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "eduoss-schema-mcp", "version": "0.1.0"},
            },
        }
    # Respond to ping, tools/list, and tools/call per MCP 2025-06-18 stdio spec.
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": build_mcp_tools(mode)}}
    # Route tool invocation and arguments through Pydantic-validated execute_mcp_tool.
    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        arguments = params.get("arguments")
        return {
            # Continue handle_jsonrpc_message step cleanly.
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": execute_mcp_tool(config, tool_name, arguments, mode=mode),
        }
    # Return JSON-RPC method-not-found error for unsupported requests.
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Unsupported MCP method {method!r}."},
    # Continue handle_jsonrpc_message step cleanly.
    }


def serve_stdio(
    config: SchemaDiscoveryConfig,
    *,
    mode: McpSurfaceMode = "single",
    stdin: IO[str] | None = None,
    stdout: IO[str] | None = None,
) -> int:
    r"""Run the newline-delimited JSON-RPC 2.0 MCP stdio loop until EOF.

    Args:
        config: Active ``SchemaDiscoveryConfig``.
        mode: Surface mode (``"single"`` or ``"split"``).
        stdin: Optional input text stream overriding ``sys.stdin``.
        stdout: Optional output text stream overriding ``sys.stdout``.

    Returns:
        Exit status code (``0`` on clean EOF).
    """
    # Read newline-delimited JSON-RPC messages until EOF, skipping blank/malformed lines.
    in_stream = sys.stdin if stdin is None else stdin
    out_stream = sys.stdout if stdout is None else stdout
    for raw_line in in_stream:
        line = raw_line.strip()
        # Continue serve_stdio step cleanly.
        if not line:
            continue
        # Parse each JSON line safely without aborting the stdio loop on malformed input.
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        # Ignore non-object JSON frames and write serialized replies with immediate flush.
        if not isinstance(parsed, dict):
            continue
        reply = handle_jsonrpc_message(parsed, config, mode=mode)
        if reply is not None:
            # Continue serve_stdio step cleanly.
            out_stream.write(json.dumps(reply) + "\n")
            out_stream.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for the EduOSS metadata-only schema discovery MCP server.

    Args:
        argv: Optional CLI argument list overriding ``sys.argv[1:]``.

    Returns:
        Process exit status code.
    """
    # Parse --mode flag and start stdio JSON-RPC server against env-derived config.
    parser = argparse.ArgumentParser(description="EduOSS database-agnostic schema discovery MCP server.")
    parser.add_argument("--mode", choices=["single", "split"], default="single", help="Expose 1 combined or 2 split tools")
    args = parser.parse_args(argv)
    # Build confined discovery config from container environment and run stdio loop.
    config = build_schema_discovery_config_from_env()
    mode: McpSurfaceMode = "split" if args.mode == "split" else "single"
    return serve_stdio(config, mode=mode)


if __name__ == "__main__":
    raise SystemExit(main())
