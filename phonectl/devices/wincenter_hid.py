"""可选 Windows 中控 HTTP HID 适配器（experimental，仅 Windows 中控环境）。

依赖外部 Windows 中控提供的 USB HID HTTP 接口及账号/授权，不属于默认依赖：
默认地址 http://127.0.0.1:8019，所有接口 POST JSON。
HTTP 响应格式/错误码随中控版本可能不同，本适配器为宽松映射：
HTTP 200 +（无错误字段或 code==0 / ok!=false）→ ok；否则错误原文截断返回。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Callable

from phonectl.devices.hid_transport import HidTransportError


class WinCenterHidTransport:
    def __init__(self, base_url: str = "http://127.0.0.1:8019", *, timeout: float = 5.0,
                 http_post: Callable[[str, dict[str, Any]], tuple[int, Any]] | None = None):
        self.base_url = (base_url or "http://127.0.0.1:8019").rstrip("/")
        self.timeout = float(timeout)
        self._http_post = http_post
        self._started = False
        self._screen: tuple[int, int] | None = None
        self._pointer = "absolute"
        self.last_error: str | None = None

    # ---- HTTP ----
    def _post(self, path: str, payload: dict[str, Any]) -> tuple[int, Any]:
        if self._http_post is not None:
            return self._http_post(path, payload)
        url = self.base_url + path
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read(1024 * 1024)
                body: Any = None
                if raw:
                    text = raw.decode("utf-8", "replace")
                    try:
                        body = json.loads(text)
                    except Exception:  # noqa: BLE001
                        body = text[:500]
                return int(resp.status), body
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read().decode("utf-8", "replace")[:300]
            except Exception:  # noqa: BLE001
                detail = ""
            return int(exc.code), detail
        except Exception as exc:  # noqa: BLE001
            raise HidTransportError(f"wincenter_unreachable: {type(exc).__name__}: {exc}") from exc

    @staticmethod
    def _resp_ok(body: Any) -> tuple[bool, str]:
        if isinstance(body, dict):
            if body.get("ok") is False:
                return False, str(body.get("error") or body.get("detail") or body)[:300]
            code = body.get("code", body.get("resultCode"))
            if code not in (None, 0, "0", 200, "200"):
                return False, str(body.get("error") or body.get("msg") or body.get("message") or body)[:300]
            err = body.get("error")
            if isinstance(err, str) and err.strip():
                return False, err.strip()[:300]
        return True, ""

    def _request(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            status, body = self._post(path, payload)
        except HidTransportError as exc:
            self.last_error = str(exc)
            return {"ok": False, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"wincenter_error: {type(exc).__name__}: {exc}"
            return {"ok": False, "error": self.last_error}
        if not isinstance(status, int) or status < 200 or status >= 300:
            detail = str(body)[:300] if body is not None else ""
            self.last_error = f"wincenter_http_{status}: {detail}"
            return {"ok": False, "error": self.last_error}
        ok, err = self._resp_ok(body)
        if not ok:
            self.last_error = f"wincenter_failed: {err}"
            return {"ok": False, "error": self.last_error}
        self.last_error = None
        return {"ok": True, "body": body}

    def _ensure_session(self) -> dict[str, Any] | None:
        if self._started:
            return None
        res = self._request("/openapi/usbhidSessionStart", {"gate": True})
        if res.get("ok"):
            self._started = True
        return res

    def status(self, timeout: float | None = None) -> dict[str, Any]:
        return {
            "ok": self.last_error is None,
            "mode": "wincenter", "pointer": self._pointer,
            "connected": self._started, "experimental": True,
            "firmware": "wincenter-usbhid", "base_url": self.base_url,
            **({"error": self.last_error} if self.last_error else {}),
        }

    # ---- 生命周期 ----
    def connect(self) -> None:
        return None

    def close(self) -> None:
        if self._started:
            try:
                self._post("/openapi/usbhidSessionStop", {})
            except Exception:  # noqa: BLE001
                pass
        self._started = False

    def call(self, cmd: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
        name = str(cmd.get("cmd") or "")
        if name == "status":
            return self.status(timeout=timeout)
        if name == "session":
            op = str(cmd.get("op") or "start")
            if op == "stop":
                self.close()
                return {"ok": True}
            res = self._request("/openapi/usbhidSessionStart", {"gate": True})
            if res.get("ok"):
                self._started = True
            return {"ok": bool(res.get("ok")), **({"error": res.get("error")} if not res.get("ok") else {})}
        started = self._ensure_session()
        if started is not None and not started.get("ok"):
            return {"ok": False, "error": started.get("error")}

        if name == "config":
            sw, sh = cmd.get("screen_w"), cmd.get("screen_h")
            if sw is None or sh is None:
                return {"ok": False, "error": "config requires screen_w/screen_h"}
            self._screen = (int(sw), int(sh))
            if cmd.get("pointer") in ("relative", "absolute"):
                self._pointer = str(cmd["pointer"])
            res = self._request("/openapi/usbhidSetScreenSize", {"width": int(sw), "height": int(sh)})
            return {"ok": bool(res.get("ok")), **({"error": res.get("error")} if not res.get("ok") else {})}
        if name == "tap":
            path, payload = "/openapi/usbhidClickPoint", {"x": int(cmd.get("x", 0)), "y": int(cmd.get("y", 0))}
        elif name == "swipe":
            path = "/openapi/usbhidSwipeToPoint"
            payload = {"x1": int(cmd.get("x1", 0)), "y1": int(cmd.get("y1", 0)),
                       "x2": int(cmd.get("x2", 0)), "y2": int(cmd.get("y2", 0)),
                       "duration": int(cmd.get("ms", 300))}
        elif name == "touch":
            act = str(cmd.get("action") or "").lower()
            table = {"down": "/openapi/usbhidTouchDown", "move": "/openapi/usbhidTouchMove",
                     "up": "/openapi/usbhidTouchUp"}
            if act not in table:
                return {"ok": False, "error": f"unknown_touch_action: {act}"}
            path, payload = table[act], {"x": int(cmd.get("x", 0)), "y": int(cmd.get("y", 0))}
        elif name == "key":
            if cmd.get("system"):
                path, payload = "/openapi/usbhidSystemKey", {"key": str(cmd["system"])}
            else:
                prefix = ",".join(cmd.get("mods") or [])
                code = str(cmd.get("code") or "")
                if not code:
                    return {"ok": False, "error": "key requires system or code"}
                path, payload = "/openapi/usbhidKeyPressChar", {"prefix": prefix, "code": code}
        elif name == "text":
            path, payload = "/openapi/usbhidInputText", {"text": str(cmd.get("text") or "")}
        elif name == "clipboard":
            # 先写剪贴板再 Cmd+V 粘贴；不同中控版本的 API 差异可在后续适配
            r1 = self._request("/openapi/usbhidSetClipboard", {"text": str(cmd.get("text") or "")})
            if not r1.get("ok"):
                return {"ok": False, "error": r1.get("error")}
            r2 = self._request("/openapi/usbhidKeyPressChar", {"prefix": "gui", "code": "v"})
            return {"ok": bool(r2.get("ok")), **({"error": r2.get("error")} if not r2.get("ok") else {})}
        else:
            return {"ok": False, "error": f"unknown_cmd: {name}"}
        res = self._request(path, payload)
        return {"ok": bool(res.get("ok")), **({"error": res.get("error")} if not res.get("ok") else {})}
