"""MCP server（streamable-http）：把 phone-ctl 的能力外放给 Cursor/Claude/Hermes。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp.server.mcpserver import Image, MCPServer

from phonectl.ai.multi import MULTI_TOOL_NAMES, execute_multi_tool
from phonectl.ai.selectors import SelectorError, device_catalog, resolve_devices
from phonectl.evidence.diff import diff_paths
from phonectl.service import AppState


def _image_format(data: bytes) -> str:
    """按魔数判断截图格式（MCP image 块必须声明与实际字节一致的 mime，否则会被客户端拒收）。"""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    raise ValueError("截图格式不支持（仅 png/jpeg/webp/gif）")


def build_mcp(state: AppState) -> MCPServer:
    server = MCPServer(
        name="phone-ctl",
        instructions="手机自动化控制台：列设备、定位元素、点按/输入、跑流程并取证据。坐标一律归一化 0..1。"
                     "多设备工具接受 devices 选择器（{mode:'all'|'group'|'ids'|'single'} 或 'all'/'group:名'/'id1,id2'）；"
                     "省略时仅当只连一台设备才默认选中它。写操作支持 dry_run=true 只规划不执行。",
    )

    def _targets_for(devices: Any) -> list[str]:
        """解析多设备选择的默认目标（省略时单设备自动选中，多设备必须显式指定）。"""
        try:
            if devices is None:
                cat = device_catalog(state)
                if not cat:
                    raise ValueError("没有已连接的设备")
                if len(cat) > 1:
                    raise ValueError(
                        f"检测到 {len(cat)} 台设备，请用 devices 选择器指定目标"
                        "（{mode:'all'|'group'|'ids'|'single'} 或 'all'/'group:名'/id1,id2）"
                    )
                return [cat[0]["id"]]
            return resolve_devices(state, devices, max_devices=32)
        except SelectorError as exc:
            raise ValueError(str(exc)) from exc

    def _as_error(exc: Exception) -> dict[str, Any]:
        """把选择器/参数错误变成结构化 tool 结果，便于模型自我纠正（MCP 不暴露原始异常文本）。"""
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @server.tool()
    def devices_list() -> list[dict[str, Any]]:
        """列出已连接设备（id / platform / state / name）。"""
        state.refresh_devices()
        return [d.model_dump() for d in state.pool.list_devices()]

    @server.tool()
    def list_devices(devices: dict[str, Any] | list[str] | str | None = None) -> dict[str, Any]:
        """列出设备（含 alias/selected）与已保存分组；多设备任务开始先用它确认设备。"""
        try:
            return execute_multi_tool(state, _targets_for(devices) if devices is not None else [],
                                      "list_devices", {"devices": devices})
        except Exception as exc:  # noqa: BLE001
            return _as_error(exc)

    @server.tool()
    def observe(device_id: str, include_image: bool = False) -> Any:
        """读取当前屏幕：节点树、可见文本、截图路径与视口尺寸；include_image=true 时同时返回截图（模型可直接看图）。"""
        obs = state.observe(device_id).model_dump()
        if not include_image:
            return obs
        png = state.screenshot(device_id)
        return [obs, Image(data=png, format=_image_format(png))]

    @server.tool()
    def observe_many(devices: dict[str, Any] | list[str] | str | None = None) -> dict[str, Any]:
        """并发读取多台目标设备当前屏幕（screen_text / 节点数 / 视口）；只读，安全。"""
        try:
            return execute_multi_tool(state, _targets_for(devices), "observe_many", {"devices": devices})
        except Exception as exc:  # noqa: BLE001
            return _as_error(exc)

    @server.tool()
    def find(device_id: str, target: str, by: str = "auto") -> dict[str, Any]:
        """定位元素（tree → ocr → template → vlm 降级），返回归一化 bbox、来源与置信度。"""
        return state.locate(device_id, target, by=by).model_dump()

    @server.tool()
    def tap_text(device_id: str, target: str, by: str = "auto", dry_run: bool = False) -> dict[str, Any]:
        """按文字定位后点按；定位失败报错且不会触碰设备；dry_run=true 只定位返回 planned。"""
        if dry_run:
            loc = state.locate(device_id, target, by=by)
            return {"ok": True, "dry_run": True, "planned": "tap_text", "target": target, **loc.model_dump()}
        return state.tap_text(device_id, target, by=by).model_dump()

    @server.tool()
    def tap_text_many(target: str, by: str = "auto",
                      devices: dict[str, Any] | list[str] | str | None = None,
                      dry_run: bool = False) -> dict[str, Any]:
        """在多台目标设备上按文字定位并点按；任一台定位失败不盲点并返回该台 error；支持 dry_run。"""
        args: dict[str, Any] = {"target": target, "by": by, "devices": devices}
        try:
            return execute_multi_tool(state, _targets_for(devices), "tap_text_many", args, dry_run=dry_run)
        except Exception as exc:  # noqa: BLE001
            return _as_error(exc)

    @server.tool()
    def broadcast_action(action: str, x: float | None = None, y: float | None = None, norm: bool = True,
                         x1: float | None = None, y1: float | None = None, x2: float | None = None,
                         y2: float | None = None, duration_ms: int | None = None, text: str | None = None,
                         key: str | None = None, jitter_ms: int = 0,
                         devices: dict[str, Any] | list[str] | str | None = None,
                         dry_run: bool = False) -> dict[str, Any]:
        """向多台目标设备广播同一动作：tap {x,y,norm} / swipe {x1,y1,x2,y2,duration_ms} / type {text} / press {key:home|back}。"""
        args: dict[str, Any] = {"action": action, "devices": devices}
        for k, v in (("x", x), ("y", y), ("norm", norm), ("x1", x1), ("y1", y1), ("x2", x2), ("y2", y2),
                     ("duration_ms", duration_ms), ("text", text), ("key", key), ("jitter_ms", jitter_ms)):
            if v is not None:
                args[k] = v
        try:
            return execute_multi_tool(state, _targets_for(devices), "broadcast_action", args, dry_run=dry_run)
        except Exception as exc:  # noqa: BLE001
            return _as_error(exc)

    @server.tool()
    def tap_xy(device_id: str, x: float, y: float, norm: bool = True, dry_run: bool = False) -> dict[str, Any]:
        """按坐标点按；norm=True 时 x/y 为 0..1 归一化坐标；dry_run=true 只规划不执行。"""
        if dry_run:
            return {"ok": True, "dry_run": True, "planned": "tap_xy", "x": x, "y": y, "norm": norm}
        state.tap_xy(device_id, x, y, norm=norm)
        return {"ok": True}

    @server.tool()
    def swipe(device_id: str, x1: float, y1: float, x2: float, y2: float,
              duration_ms: int = 300, norm: bool = True, dry_run: bool = False) -> dict[str, Any]:
        """滑动（起点→终点）；dry_run=true 只规划不执行。"""
        if dry_run:
            return {"ok": True, "dry_run": True, "planned": "swipe",
                    "x1": x1, "y1": y1, "x2": x2, "y2": y2, "duration_ms": duration_ms, "norm": norm}
        state.swipe(device_id, x1, y1, x2, y2, duration_ms, norm=norm)
        return {"ok": True}

    @server.tool()
    def type_text(device_id: str, text: str, dry_run: bool = False) -> dict[str, Any]:
        """向当前聚焦输入框输入文本；dry_run=true 只规划不执行。"""
        if dry_run:
            return {"ok": True, "dry_run": True, "planned": "type_text", "text": text}
        state.type_text(device_id, text)
        return {"ok": True}

    @server.tool()
    def wait_text(device_id: str, text: str, timeout: float = 6.0) -> dict[str, Any]:
        """等待屏幕出现指定文本（有界轮询）。"""
        return {"found": state.wait_text(device_id, text, timeout=timeout)}

    @server.tool()
    def run_flow(flow_name: str, device_id: str | None = None, vars: dict[str, str] | None = None,
                 flows: str | None = None, wait: bool = False) -> dict[str, Any]:
        """跑一条流程；wait=False 立即返回 run_id，之后用 run_status 查询。"""
        if wait:
            res = state.run_sync(flow_name, device_id, vars or {}, flows=flows)
            return res.model_dump()
        return state.start_run(flow_name, device_id, vars or {}, flows=flows).snapshot()

    @server.tool()
    def run_status(run_id: str) -> dict[str, Any]:
        """查询 run 状态与步骤结果。"""
        return state.run_status(run_id)

    @server.tool()
    def flows_list(flows: str | None = None) -> list[dict[str, Any]]:
        """列出可用流程（名称 / 描述 / 步数）。"""
        return [{"name": f.name, "description": f.description, "steps": len(f.steps)}
                for f in state.load_flows(flows).values()]

    @server.tool()
    def screenshot(device_id: str) -> Any:
        """截当前屏幕，落盘到 data_root/screenshots 并返回路径 + 截图内容（模型可直接看图确认界面）。"""
        png = state.screenshot(device_id)
        fmt = _image_format(png)
        out = state.cfg.data_root / "screenshots"
        out.mkdir(parents=True, exist_ok=True)
        import time

        ext = "png" if fmt == "png" else "jpg"
        path = out / f"shot-{int(time.time() * 1000)}.{ext}"
        path.write_bytes(png)
        return [{"path": str(path), "bytes": len(png), "format": fmt}, Image(data=png, format=fmt)]

    @server.tool()
    def record_start() -> dict[str, Any]:
        """开始录制手动操作（tap/type/observe/back）。"""
        state.recorder.start()
        return {"recording": True}

    @server.tool()
    def record_stop(name: str | None = None) -> dict[str, Any]:
        """停止录制并返回生成的 flow（同时落盘 profiles/recorded-*.json）。"""
        state.recorder.stop()
        flow = state.recorder.to_flow(name)
        import json

        path = state.cfg.profiles_dir / f"{flow['name']}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({flow["name"]: flow}, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"flow": flow, "path": str(path)}

    @server.tool()
    def runs_diff(a: str, b: str) -> dict[str, Any]:
        """对比两次 run 的步骤覆盖与结果变化。"""
        return diff_paths(Path(a), Path(b))

    return server


class TokenGuard:
    """MCP HTTP 入口的 token 守卫（X-PhoneCtl-Token 头或 ?token= 查询参数）。

    参考 `phonectl/server/security.py` 的控制面校验语义：未配置 token 时放行（本地单机），
    配置后所有 HTTP 请求必须带正确 token；用 constant-time 比较避免时序泄漏。
    """

    def __init__(self, app: Any, token: str):
        self.app = app
        self.token = token

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            import hmac
            from urllib.parse import parse_qs

            headers = {k.lower(): v for k, v in (scope.get("headers") or [])}
            supplied = (headers.get(b"x-phonectl-token") or b"").decode("latin-1")
            if not supplied:
                qs = parse_qs((scope.get("query_string") or b"").decode("latin-1"))
                supplied = (qs.get("token") or [""])[0]
            if not hmac.compare_digest(supplied, self.token):
                body = b'{"detail":"unauthorized"}'
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


def run_mcp_http(server: Any, *, host: str, port: int, token: str = "") -> None:
    """启动 MCP streamable-http；配置了 token 时套 TokenGuard。"""
    import anyio
    import uvicorn

    app = server.streamable_http_app(host=host)
    guarded = TokenGuard(app, token) if token else app

    async def _serve() -> None:
        config = uvicorn.Config(guarded, host=host, port=port, log_config=None)
        await uvicorn.Server(config).serve()

    anyio.run(_serve)
