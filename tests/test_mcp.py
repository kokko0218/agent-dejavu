import json
import subprocess
import sys

from dejavu import add, set_state


def test_stdio_mcp(monkeypatch):
    monkeypatch.setenv("DEJAVU_EMBEDDER", "fake")
    fact = add("fact", "Cache compiler outputs for faster builds.")["record"]
    state = set_state("build.mode", "Use debug mode.")["record"]

    def request(request_id, method, params=None):
        return json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}})

    requests = [
        request(1, "initialize", {"protocolVersion": "2025-06-18"}),
        '{"jsonrpc":"2.0","method":"notifications/initialized"}',
        request(2, "tools/list"),
        request(3, "tools/call", {"name": "memory_search", "arguments": {"query": "compiler cache", "k": 1}}),
        request(4, "tools/call", {"name": "memory_get", "arguments": {"id": "build.mode"}}),
        request(5, "tools/call", {"name": "memory_get", "arguments": {"id": fact["id"]}}),
        request(6, "tools/call", {"name": "memory_search", "arguments": {"query": "", "k": True}}),
        "{malformed",
        request(7, "ping"),
        request(8, "unknown"),
    ]
    process = subprocess.run([sys.executable, "-m", "dejavu.mcp"], text=True, capture_output=True,
                             input="\n".join(requests) + "\n", timeout=10, check=True)
    assert process.stderr == ""
    responses = [json.loads(line) for line in process.stdout.splitlines()]
    assert [response["id"] for response in responses] == [1, 2, 3, 4, 5, 6, None, 7, 8]
    assert all(response["jsonrpc"] == "2.0" for response in responses)
    assert responses[0]["result"]["protocolVersion"] == "2025-06-18"
    assert [tool["name"] for tool in responses[1]["result"]["tools"]] == ["memory_search", "memory_get"]

    def tool_result(response):
        return json.loads(response["result"]["content"][0]["text"])

    assert [hit["record"] for hit in tool_result(responses[2])["records"]] == [fact]
    assert tool_result(responses[3])["record"] == state
    assert tool_result(responses[4])["record"] == fact
    assert responses[5]["error"]["code"] == -32602
    assert responses[6]["error"]["code"] == -32700
    assert responses[7]["result"] == {}
    assert responses[8]["error"]["code"] == -32601
