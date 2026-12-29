"""MCP stdio 客户端（M21）：连接第三方 MCP server，initialize / tools/list / tools/call。

支持两种 stdio 消息帧：
- newline（MCP 规范 2024-11-05 风格，每行一个 JSON 对象，默认）
- content-length（LSP 风格：`Content-Length: N\\r\\n\\r\\n<body>`，framing="lsp"）
"""
from __future__ import annotations

import json
import os
import queue
import shlex
import subprocess
import threading
import time
from typing import Any


class McpClientError(RuntimeError):
    pass


class McpTimeoutError(McpClientError):
    pass


class McpStdioClient:
    def __init__(self, command: list[str] | str, *, env: dict[str, str] | None = None,
                 cwd: str | None = None, timeout: float = 20.0, framing: str = "newline"):
        self.command = shlex.split(command) if isinstance(command, str) else list(command)
        if not self.command:
            raise McpClientError("command 不能为空")
        self.env = {**os.environ, **(env or {})}
        self.cwd = cwd
        self.timeout = float(timeout)
        if framing not in ("newline", "lsp"):
            raise McpClientError("framing 必须是 newline 或 lsp")
        self.framing = framing
        self._proc: subprocess.Popen[bytes] | None = None
        self._q: "queue.Queue[Any]" = queue.Queue()
        self._next_id = 0
        self._lock = threading.Lock()
        self._initialized = False
        self._stderr_buf: list[str] = []
        self.server_info: dict[str, Any] = {}

    # ---- 生命周期 ----
    def start(self) -> "McpStdioClient":
        if self._proc is not None:
            return self
        try:
            self._proc = subprocess.Popen(
                self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, env=self.env, cwd=self.cwd, bufsize=0)
        except Exception as exc:  # noqa: BLE001
            raise McpClientError(f"启动 MCP server 失败: {type(exc).__name__}: {exc}") from exc
        threading.Thread(target=self._reader_loop, daemon=True, name="mcp-reader").start()
        threading.Thread(target=self._stderr_loop, daemon=True, name="mcp-stderr").start()
        return self

    def stop(self) -> None:
        p = self._proc
        if p is None:
            return
        self._proc = None
        try:
            if p.stdin:
                p.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            p.terminate()
            p.wait(timeout=2)
        except Exception:  # noqa: BLE001
            try:
                p.kill()
            except Exception:  # noqa: BLE001
                pass
        self._q.put(None)

    def __enter__(self) -> "McpStdioClient":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()

    @property
    def stderr_tail(self) -> str:
        return "".join(self._stderr_buf)[-2000:]

    # ---- 后台读取 ----
    def _stderr_loop(self) -> None:
        p = self._proc
        if p is None or p.stderr is None:
            return
        try:
            while True:
                line = p.stderr.readline()
                if not line:
                    break
                self._stderr_buf.append(line.decode("utf-8", "replace"))
                if len(self._stderr_buf) > 200:
                    del self._stderr_buf[:100]
        except Exception:  # noqa: BLE001
            pass

    def _reader_loop(self) -> None:
        p = self._proc
        if p is None or p.stdout is None:
            return
        stream = p.stdout
        try:
            while True:
                if self.framing == "lsp":
                    raw = self._read_lsp(stream)
                else:
                    raw = self._read_newline(stream)
                if raw is None:
                    break
                try:
                    self._q.put(json.loads(raw.decode("utf-8")))
                except Exception:  # noqa: BLE001
                    # 忽略非 JSON 噪声行
                    continue
        except Exception as exc:  # noqa: BLE001
            self._q.put(McpClientError(f"MCP 读取失败: {type(exc).__name__}: {exc}"))
        finally:
            self._q.put(None)

    @staticmethod
    def _read_newline(stream: Any) -> bytes | None:
        while True:
            line = stream.readline()
            if not line:
                return None
            s = line.strip()
            if not s:
                continue
            # 容错：上游其实用了 LSP 帧（Content-Length 头）
            if s.lower().startswith(b"content-length:"):
                try:
                    n = int(s.split(b":", 1)[1].strip())
                except Exception:  # noqa: BLE001
                    return None
                while True:
                    h = stream.readline()
                    if h in (b"\r\n", b"\n", b""):
                        break
                return stream.read(n)
            return s

    @staticmethod
    def _read_lsp(stream: Any) -> bytes | None:
        length: int | None = None
        while True:
            line = stream.readline()
            if not line:
                return None
            s = line.strip()
            if not s:
                if length is None:
                    continue
                break
            if s.lower().startswith(b"content-length:"):
                try:
                    length = int(s.split(b":", 1)[1].strip())
                except Exception:  # noqa: BLE001
                    return None
        return stream.read(length or 0)

    # ---- JSON-RPC ----
    def _write(self, msg: dict[str, Any]) -> None:
        p = self._proc
        if p is None or p.stdin is None:
            raise McpClientError("MCP client 未启动")
        body = json.dumps(msg, ensure_ascii=False).encode("utf-8")
        with self._lock:
            if self.framing == "lsp":
                header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
                p.stdin.write(header + body)
            else:
                p.stdin.write(body + b"\n")
            p.stdin.flush()

    def _request(self, method: str, params: dict[str, Any] | None = None,
                 timeout: float | None = None) -> dict[str, Any]:
        if self._proc is None:
            self.start()
        self._next_id += 1
        rid = self._next_id
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        self._write(msg)
        deadline = time.monotonic() + (timeout if timeout is not None else self.timeout)
        while True:
            remain = deadline - time.monotonic()
            if remain <= 0:
                raise McpTimeoutError(f"MCP {method} 超时（{timeout or self.timeout}s）；stderr: {self.stderr_tail[-500:]}")
            try:
                item = self._q.get(timeout=remain)
            except queue.Empty as exc:
                raise McpTimeoutError(f"MCP {method} 超时（{timeout or self.timeout}s）；stderr: {self.stderr_tail[-500:]}") from exc
            if item is None:
                raise McpClientError(f"MCP server 已退出（method={method}）；stderr: {self.stderr_tail[-500:]}")
            if isinstance(item, Exception):
                raise item
            if not isinstance(item, dict):
                continue
            if item.get("id") != rid:
                # 通知或服务端请求（暂不处理），丢弃继续等
                continue
            if "error" in item and item["error"]:
                err = item["error"]
                raise McpClientError(f"MCP error {err.get('code')}: {err.get('message')}")
            return item.get("result") or {}

    def _notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._write(msg)

    # ---- MCP 高层 API ----
    def initialize(self, *, client_name: str = "phone-ctl", client_version: str = "0.1.0",
                   protocol_version: str = "2024-11-05") -> dict[str, Any]:
        if self._initialized:
            return self.server_info
        res = self._request("initialize", {
            "protocolVersion": protocol_version,
            "capabilities": {},
            "clientInfo": {"name": client_name, "version": client_version},
        })
        self.server_info = res or {}
        try:
            self._notify("notifications/initialized")
        except Exception:  # noqa: BLE001
            pass
        self._initialized = True
        return self.server_info

    def list_tools(self) -> list[dict[str, Any]]:
        if not self._initialized:
            self.initialize()
        res = self._request("tools/list", {})
        return list((res or {}).get("tools") or [])

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None,
                  timeout: float | None = None) -> dict[str, Any]:
        if not self._initialized:
            self.initialize()
        return self._request("tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout)
