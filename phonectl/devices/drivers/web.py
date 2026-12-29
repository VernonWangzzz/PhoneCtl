"""Web 自动化驱动（Chrome DevTools Protocol / CDP，M23）。

连接任意已开启远程调试的 Chrome/Chromium：
  google-chrome --headless=new --remote-debugging-port=9222 ...
  export PHONECTL_WEB_CDP_URL=http://127.0.0.1:9222
  phonectl devices    # 看到 web-<target_id> 设备

能力：list_devices / observe(DOM 节点+文本) / screenshot(PNG) / screenshot_jpeg / tap / swipe /
type_text / press(enter/back/home) / launch(URL) / screen_size。
不依赖 Playwright；仅 httpx + websockets。
"""
from __future__ import annotations

import base64
import json
import os
import time
from typing import Any

from phonectl.devices.drivers.base import DriverError
from phonectl.models import Device, Observation

_OBSERVE_JS = r"""
(() => {
  const sel = 'button,a,input,textarea,select,[role=button],[onclick]';
  const nodes = [];
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) continue;
    let label = '';
    if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') {
      label = el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.value || el.name || '';
    } else {
      label = (el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || el.value || '').trim();
    }
    nodes.push({
      type: el.tagName.toLowerCase(),
      label: String(label).slice(0, 200),
      value: String(el.value || '').slice(0, 200),
      id: el.id || '',
      rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
    });
  }
  return {
    width: window.innerWidth, height: window.innerHeight,
    url: location.href, title: document.title,
    text: (document.body ? document.body.innerText : '').slice(0, 5000),
    nodes: nodes,
  };
})()
"""


def is_own_ui_url(url: str | None, *, http_port: str | None = None, agent_port: str | None = None) -> bool:
    """过滤掉 PhoneCtl 自己的窗口（设备墙 127.0.0.1:<HTTP_PORT>、Agent 会话 127.0.0.1:<AGENT_PORT>、
    devtools、chrome://），其余 target（含 about:blank 的自动化窗口）才算 web 设备。"""
    u = str(url or "").lower()
    if u.startswith(("devtools://", "chrome://", "chrome-extension://", "edge://", "electron-resource://")):
        return True
    try:
        from urllib.parse import urlparse

        p = urlparse(u)
    except Exception:  # noqa: BLE001
        return False
    if p.scheme not in ("http", "https"):
        return False
    host = (p.hostname or "").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        return False
    hp = str(http_port or os.environ.get("PHONECTL_HTTP_PORT") or "8840")
    ap = str(agent_port or os.environ.get("PHONECTL_AGENT_PORT") or "8830")
    port = str(p.port or ("443" if p.scheme == "https" else "80"))
    return port in (hp, ap)


class WebCdpDriver:
    platform = "web"

    def __init__(self, cdp_url: str | None = None, *, timeout: float = 8.0):
        self.cdp_url = (cdp_url or os.environ.get("PHONECTL_WEB_CDP_URL") or "").rstrip("/")
        self.timeout = float(timeout)
        self._seq = 0

    # ---- CDP 基础 ----
    def _http(self, path: str, method: str = "GET") -> Any:
        import httpx

        try:
            r = httpx.request(method, f"{self.cdp_url}{path}", timeout=self.timeout)
            r.raise_for_status()
            return r.json()
        except Exception as exc:  # noqa: BLE001
            raise DriverError(f"CDP HTTP 失败: {type(exc).__name__}: {exc}") from exc

    def _targets(self) -> list[dict[str, Any]]:
        try:
            data = self._http("/json")
        except DriverError:
            return []
        return [t for t in data if str(t.get("type")) == "page"]

    def _find(self, device_id: str) -> dict[str, Any]:
        for t in self._targets():
            if f"web-{t.get('id')}" == device_id:
                return t
        raise DriverError(f"未知 web 设备: {device_id}（检查 PHONECTL_WEB_CDP_URL 或页面已关闭）")

    def _call(self, device_id: str, method: str, params: dict[str, Any] | None = None) -> Any:
        from websockets.sync.client import connect

        t = self._find(device_id)
        ws_url = t.get("webSocketDebuggerUrl")
        if not ws_url:
            raise DriverError(f"页面没有 webSocketDebuggerUrl: {device_id}")
        self._seq += 1
        cid = self._seq
        try:
            with connect(ws_url, max_size=None, open_timeout=self.timeout, close_timeout=1) as ws:
                ws.send(json.dumps({"id": cid, "method": method, "params": params or {}}))
                deadline = time.monotonic() + self.timeout
                while time.monotonic() < deadline:
                    raw = ws.recv(timeout=max(0.05, deadline - time.monotonic()))
                    msg = json.loads(raw)
                    if msg.get("id") != cid:
                        continue
                    if "error" in msg:
                        raise DriverError(f"CDP {method} 错误: {msg['error']}")
                    return msg.get("result") or {}
        except DriverError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise DriverError(f"CDP {method} 失败: {type(exc).__name__}: {exc}") from exc
        raise DriverError(f"CDP {method} 超时")

    def _eval(self, device_id: str, expr: str) -> Any:
        res = self._call(device_id, "Runtime.evaluate", {
            "expression": expr, "returnByValue": True, "awaitPromise": True})
        if res.get("exceptionDetails"):
            raise DriverError(f"JS 异常: {res['exceptionDetails']}")
        return (res.get("result") or {}).get("value")

    # ---- Driver 接口 ----
    def list_devices(self) -> list[Device]:
        if not self.cdp_url:
            return []
        out: list[Device] = []
        for t in self._targets():
            if is_own_ui_url(t.get("url")):
                continue
            out.append(Device(
                id=f"web-{t.get('id')}", platform="web",
                name=str(t.get("title") or t.get("url") or "web"),
                state="ready",
                meta={"url": t.get("url"), "target_id": t.get("id"), "cdp": self.cdp_url},
            ))
        return out

    def observe(self, device_id: str) -> Observation:
        data = self._eval(device_id, _OBSERVE_JS) or {}
        nodes = data.get("nodes") if isinstance(data.get("nodes"), list) else []
        text = str(data.get("text") or "")
        title = str(data.get("title") or "")
        url = str(data.get("url") or "")
        header = f"{title} {url}".strip()
        return Observation(
            device_id=device_id,
            screen_text=(header + "\n" + text).strip() if header else text,
            nodes=nodes,
            shot_path=None,
            width=int(data.get("width") or 0) or None,
            height=int(data.get("height") or 0) or None,
        )

    def screenshot(self, device_id: str) -> bytes:
        res = self._call(device_id, "Page.captureScreenshot", {"format": "png"})
        raw = res.get("data")
        if not raw:
            raise DriverError("CDP 截图无数据")
        return base64.b64decode(raw)

    def screenshot_jpeg(self, device_id: str, quality: int = 60) -> bytes:
        res = self._call(device_id, "Page.captureScreenshot", {"format": "jpeg", "quality": int(quality)})
        raw = res.get("data")
        if not raw:
            raise DriverError("CDP 截图无数据")
        return base64.b64decode(raw)

    def screen_size(self, device_id: str) -> tuple[int, int]:
        v = self._eval(device_id, "({w: window.innerWidth, h: window.innerHeight})") or {}
        return int(v.get("w") or 0), int(v.get("h") or 0)

    def tap(self, device_id: str, x: float, y: float, *, norm: bool = True) -> None:
        if norm:
            w, h = self.screen_size(device_id)
            if w <= 0 or h <= 0:
                raise DriverError("无法获取页面尺寸")
            px, py = x * w, y * h
        else:
            px, py = x, y
        base = {"x": px, "y": py, "button": "left", "clickCount": 1}
        self._call(device_id, "Input.dispatchMouseEvent", {"type": "mouseMoved", "x": px, "y": py})
        self._call(device_id, "Input.dispatchMouseEvent", {"type": "mousePressed", **base})
        self._call(device_id, "Input.dispatchMouseEvent", {"type": "mouseReleased", **base})

    def swipe(self, device_id: str, x1: float, y1: float, x2: float, y2: float,
              duration_ms: int = 300, *, norm: bool = True) -> None:
        if norm:
            w, h = self.screen_size(device_id)
            if w <= 0 or h <= 0:
                raise DriverError("无法获取页面尺寸")
            x1, y1, x2, y2 = x1 * w, y1 * h, x2 * w, y2 * h
        steps = max(2, min(20, int(duration_ms / 25) or 2))
        self._call(device_id, "Input.dispatchMouseEvent", {
            "type": "mousePressed", "x": x1, "y": y1, "button": "left", "clickCount": 1})
        for i in range(1, steps + 1):
            f = i / steps
            self._call(device_id, "Input.dispatchMouseEvent", {
                "type": "mouseMoved", "x": x1 + (x2 - x1) * f, "y": y1 + (y2 - y1) * f,
                "button": "left", "buttons": 1})
        self._call(device_id, "Input.dispatchMouseEvent", {
            "type": "mouseReleased", "x": x2, "y": y2, "button": "left", "clickCount": 1})

    def type_text(self, device_id: str, text: str) -> None:
        # 优先 Input.insertText（作用于当前焦点元素）；若无焦点元素则尝试聚焦第一个可见输入框
        focused = self._eval(device_id, "document.activeElement && document.activeElement.tagName")
        if not focused or focused in ("BODY", "HTML"):
            self._eval(device_id, """(() => {
              const el = document.querySelector('input,textarea,[contenteditable=true]');
              if (el) { el.focus(); return true; } return false;
            })()""")
        self._call(device_id, "Input.insertText", {"text": text})

    def press(self, device_id: str, key: str) -> None:
        k = (key or "").lower()
        if k in ("back", "browser_back"):
            self._eval(device_id, "history.back()")
            return
        if k in ("home", "browser_home"):
            self._call(device_id, "Page.navigate", {"url": "about:blank"})
            return
        keymap = {"enter": ("Enter", 13), "tab": ("Tab", 9), "escape": ("Escape", 27),
                  "esc": ("Escape", 27), "space": (" ", 32)}
        if k in keymap:
            name, code = keymap[k]
            for typ in ("keyDown", "keyUp"):
                self._call(device_id, "Input.dispatchKeyEvent", {
                    "type": typ, "key": name, "code": name, "windowsVirtualKeyCode": code,
                    "nativeVirtualKeyCode": code,
                    **({"text": "\r"} if name == "Enter" and typ == "keyDown" else {}),
                })
            return
        raise DriverError(f"web 驱动不支持按键: {key}")

    def launch(self, device_id: str, bundle: str) -> None:
        url = str(bundle or "").strip()
        if not url:
            raise DriverError("launch 需要 URL")
        if "://" not in url:
            url = "https://" + url
        self._call(device_id, "Page.navigate", {"url": url})

    def repair(self, device_id: str | None = None, *, rebuild: bool = False) -> bool:
        return bool(self.list_devices())
