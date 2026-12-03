"""Serve read-only memory tools over newline-delimited MCP stdio."""

from __future__ import annotations

import json
import math
import sys

from . import __version__, get, search

_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

_TOOLS = [
    {
        "name": "memory_search",
        "description": "Search current memory records by relevance.",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string"},
                           "k": {"type": "integer", "minimum": 0, "default": 6}},
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "memory_get",
        "description": "Read a memory record by ID or state key.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
            "additionalProperties": False,
        },
    },
]


class _RPCError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _call_tool(params):
    arguments = params.get("arguments", {})
    if not isinstance(arguments, dict):
        raise _RPCError(-32602, "Invalid tool arguments")
    if params.get("name") == "memory_search":
        query, k = arguments.get("query"), arguments.get("k", 6)
        if (not isinstance(query, str) or type(k) is not int or k < 0
                or arguments.keys() - {"query", "k"}):
            raise _RPCError(-32602, "Expected a query string and optional non-negative integer k")
        result = search(query, k=k)
    elif params.get("name") == "memory_get":
        key = arguments.get("id")
        if not isinstance(key, str) or not key or arguments.keys() - {"id"}:
            raise _RPCError(-32602, "Expected a record ID or state key in id")
        result = get(key)
        if not result["ok"]:
            raise _RPCError(-32000, "Memory record not found")
    else:
        raise _RPCError(-32602, "Unknown tool")
    return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}


def _dispatch(method, params):
    if method == "initialize":
        version = params.get("protocolVersion", _PROTOCOL_VERSIONS[0])
        if not isinstance(version, str):
            raise _RPCError(-32602, "Expected a protocol version string")
        return {"protocolVersion": version if version in _PROTOCOL_VERSIONS else _PROTOCOL_VERSIONS[0],
                "serverInfo": {"name": "dejavu", "version": __version__},
                "capabilities": {"tools": {}}}
    if method == "tools/list":
        return {"tools": _TOOLS}
    if method == "tools/call":
        return _call_tool(params)
    if method == "ping":
        return {}
    raise _RPCError(-32601, "Method not found")


def _error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _handle(request):
    if (not isinstance(request, dict) or request.get("jsonrpc") != "2.0"
            or not isinstance(request.get("method"), str)):
        return _error(None, -32600, "Invalid request")
    if "id" not in request:
        return None
    request_id = request["id"]
    if (request_id is not None and type(request_id) not in (str, int, float)
            or type(request_id) is float and not math.isfinite(request_id)):
        return _error(None, -32600, "Invalid request ID")
    params = request.get("params", {})
    if not isinstance(params, dict):
        return _error(request_id, -32602, "Invalid params")
    try:
        result = _dispatch(request["method"], params)
    except _RPCError as exc:
        return _error(request_id, exc.code, str(exc))
    except Exception:
        return _error(request_id, -32603, "Memory operation failed")
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _invalid_constant(value):
    raise ValueError(f"Invalid JSON constant: {value}")


def main() -> int:
    for line in sys.stdin.buffer:
        try:
            request = json.loads(line.decode("utf-8"), parse_constant=_invalid_constant)
        except (ValueError, RecursionError):
            response = _error(None, -32700, "Parse error")
        else:
            response = _handle(request)
        if response is not None:
            print(json.dumps(response, allow_nan=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
