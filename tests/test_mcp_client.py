from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from phonectl.mcp_client import (
    McpClientError,
    McpStdioClient,
    McpTimeoutError,
)

FAKE_SERVER = r'''
import json, sys, time
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    rid = msg.get("id")
    if method == "initialize":
        print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake-mcp", "version": "0.1"}}}), flush=True)
    elif method == "notifications/initialized":
        continue
    elif method == "tools/list":
        print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"tools": [
            {"name": "echo", "description": "echo text", "inputSchema": {"type": "object"}},
            {"name": "add", "description": "add numbers", "inputSchema": {"type": "object"}},
            {"name": "sleep", "description": "sleep", "inputSchema": {"type": "object"}},
            {"name": "boom", "description": "raise error", "inputSchema": {"type": "object"}},
        ]}}), flush=True)
    elif method == "tools/call":
        p = msg.get("params") or {}
        name, args = p.get("name"), p.get("arguments") or {}
        if name == "echo":
            print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": "echo:" + str(args.get("text", ""))}],
                "isError": False}}), flush=True)
        elif name == "add":
            print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": str(int(args["a"]) + int(args["b"]))}]}}), flush=True)
        elif name == "sleep":
            time.sleep(float(args.get("seconds", 1)))
            print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"content": []}}), flush=True)
        elif name == "boom":
            print(json.dumps({"jsonrpc": "2.0", "id": rid,
                              "error": {"code": -32000, "message": "boom"}}), flush=True)
        else:
            print(json.dumps({"jsonrpc": "2.0", "id": rid,
                              "error": {"code": -32601, "message": "unknown tool"}}), flush=True)
'''


@pytest.fixture
def server_path(tmp_path: Path) -> Path:
    p = tmp_path / "fake_mcp.py"
    p.write_text(FAKE_SERVER, encoding="utf-8")
    return p


def test_mcp_initialize_list_and_call(server_path: Path):
    cmd = [sys.executable, str(server_path)]
    with McpStdioClient(cmd, timeout=5) as client:
        info = client.initialize()
        assert info["serverInfo"]["name"] == "fake-mcp"
        tools = client.list_tools()
        assert [t["name"] for t in tools] == ["echo", "add", "sleep", "boom"]
        r = client.call_tool("echo", {"text": "你好"})
        assert r["content"][0]["text"] == "echo:你好" and r["isError"] is False
        r2 = client.call_tool("add", {"a": 2, "b": 3})
        assert r2["content"][0]["text"] == "5"
        with pytest.raises(McpClientError) as ei:
            client.call_tool("boom", {})
        assert "boom" in str(ei.value) and "-32000" in str(ei.value)
        with pytest.raises(McpClientError):
            client.call_tool("missing", {})


def test_mcp_timeout_and_cleanup(server_path: Path):
    cmd = [sys.executable, str(server_path)]
    client = McpStdioClient(cmd, timeout=0.5)
    client.start()
    try:
        client.initialize()
        with pytest.raises(McpTimeoutError):
            client.call_tool("sleep", {"seconds": 2}, timeout=0.2)
    finally:
        client.stop()
    assert client._proc is None


def test_mcp_cli_list_and_call(server_path: Path):
    repo = Path(__file__).resolve().parents[1]
    cmd_str = f"{sys.executable} {server_path}"
    p = subprocess.run([sys.executable, "-m", "phonectl", "mcp-call", "--cmd", cmd_str, "--list"],
                       cwd=str(repo), capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
    assert "fake-mcp" in p.stdout and "echo" in p.stdout and "add" in p.stdout
    p2 = subprocess.run([sys.executable, "-m", "phonectl", "mcp-call", "--cmd", cmd_str,
                         "--tool", "echo", "--args", '{"text":"cli"}'],
                        cwd=str(repo), capture_output=True, text=True, timeout=30)
    assert p2.returncode == 0, p2.stderr
    data = json.loads(p2.stdout)
    assert data["content"][0]["text"] == "echo:cli"
