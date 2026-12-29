"""phone-ctl Python SDK（M22）：同步 REST/SSE 客户端封装。

用法：
    from phonectl_sdk import PhoneCtlClient
    c = PhoneCtlClient("http://127.0.0.1:8840", "your-token")
    print(c.health())
    print(c.devices())
    for ev in c.chat("观察当前屏幕", dry_run=True):
        print(ev)
"""
from __future__ import annotations

from typing import Any, Iterator

import httpx

__all__ = ["PhoneCtlClient", "PhoneCtlError"]


class PhoneCtlError(RuntimeError):
    def __init__(self, status_code: int, detail: Any, message: str = ""):
        self.status_code = status_code
        self.detail = detail
        super().__init__(message or f"phone-ctl HTTP {status_code}: {detail}")


class PhoneCtlClient:
    def __init__(self, base_url: str = "http://127.0.0.1:8840", token: str = "",
                 timeout: float = 30.0, client: httpx.Client | None = None):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self._owns_client = client is None
        self._client = client or httpx.Client(base_url=self.base_url, timeout=timeout)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "PhoneCtlClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ---- 内部 ----
    def _headers(self) -> dict[str, str]:
        return {"X-PhoneCtl-Token": self.token} if self.token else {}

    def _request(self, method: str, path: str, *, json: Any = None, params: dict[str, Any] | None = None,
                 raw: bool = False, timeout: float | None = None) -> Any:
        r = self._client.request(method, path, json=json, params=params, headers=self._headers(),
                                 timeout=timeout if timeout is not None else self.timeout)
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail") if r.headers.get("content-type", "").startswith("application/json") else r.text
            except Exception:  # noqa: BLE001
                detail = r.text
            raise PhoneCtlError(r.status_code, detail)
        if raw:
            return r.content
        ctype = r.headers.get("content-type", "")
        return r.json() if ctype.startswith("application/json") else r.text

    def stream_url(self, device_id: str) -> str:
        """设备 MJPEG 流地址（可直接给 <img> / OpenCV）。"""
        q = f"?token={self.token}" if self.token else ""
        return f"{self.base_url}/devices/{device_id}/stream{q}"

    # ---- 基础 / 设备 ----
    def health(self) -> dict[str, Any]:
        return self._request("GET", "/health")

    def devices(self) -> list[dict[str, Any]]:
        return self._request("GET", "/devices")

    def device(self, device_id: str) -> dict[str, Any]:
        return self._request("GET", f"/devices/{device_id}")

    def observe(self, device_id: str) -> dict[str, Any]:
        return self._request("GET", f"/devices/{device_id}/observe")

    def screenshot(self, device_id: str) -> bytes:
        return self._request("GET", f"/devices/{device_id}/screenshot", raw=True)

    def tap(self, device_id: str, x: float, y: float, *, norm: bool = True) -> dict[str, Any]:
        return self._request("POST", f"/devices/{device_id}/tap", json={"x": x, "y": y, "norm": norm})

    def swipe(self, device_id: str, x1: float, y1: float, x2: float, y2: float,
              *, duration_ms: int = 300, norm: bool = True) -> dict[str, Any]:
        return self._request("POST", f"/devices/{device_id}/swipe", json={
            "x1": x1, "y1": y1, "x2": x2, "y2": y2, "duration_ms": duration_ms, "norm": norm})

    def tap_text(self, device_id: str, target: str, *, by: str = "auto") -> dict[str, Any]:
        return self._request("POST", f"/devices/{device_id}/tap-text", json={"target": target, "by": by})

    def type_text(self, device_id: str, text: str) -> dict[str, Any]:
        return self._request("POST", f"/devices/{device_id}/type", json={"text": text})

    # ---- 流程 / 运行 ----
    def run_flow(self, name: str, device_id: str | None = None, vars: dict[str, Any] | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"vars": vars or {}}
        if device_id:
            body["device_id"] = device_id
        return self._request("POST", f"/flows/{name}/run", json=body)

    def run_status(self, run_id: str) -> dict[str, Any]:
        return self._request("GET", f"/runs/{run_id}")

    def run_report(self, run_id: str) -> str:
        return self._request("GET", f"/runs/{run_id}/report.md")

    def wait_run(self, run_id: str, *, timeout: float = 60.0, interval: float = 0.5) -> dict[str, Any]:
        import time

        deadline = time.monotonic() + timeout
        while True:
            st = self.run_status(run_id)
            if st.get("state") != "running" or time.monotonic() >= deadline:
                return st
            time.sleep(interval)

    # ---- 别名 / 分组 ----
    def targets(self) -> dict[str, Any]:
        return self._request("GET", "/groups")

    def set_alias(self, device_id: str, alias: str) -> dict[str, Any]:
        return self._request("PUT", f"/devices/{device_id}/alias", json={"alias": alias})

    def delete_alias(self, device_id: str) -> dict[str, Any]:
        return self._request("DELETE", f"/devices/{device_id}/alias")

    def save_group(self, name: str, device_ids: list[str], *, append: bool = False) -> dict[str, Any]:
        return self._request("PUT", f"/groups/{name}", json={"device_ids": device_ids, "append": append})

    def delete_group(self, name: str) -> dict[str, Any]:
        return self._request("DELETE", f"/groups/{name}")

    # ---- 群控 ----
    def group_action(self, group: str, device_ids: list[str], action: str,
                     params: dict[str, Any] | None = None, *, jitter_ms: int = 300) -> dict[str, Any]:
        return self._request("POST", f"/groups/{group}/actions",
                             json={"device_ids": device_ids, "action": action, "params": params or {},
                                   "jitter_ms": jitter_ms})

    def group_run(self, group: str, device_ids: list[str], flow: str,
                  vars: dict[str, Any] | None = None, *, jitter_ms: int = 800) -> dict[str, Any]:
        return self._request("POST", f"/groups/{group}/run",
                             json={"device_ids": device_ids, "flow": flow, "vars": vars or {},
                                   "jitter_ms": jitter_ms})

    def group_script(self, group: str, *, source: str | None = None, script_id: str | None = None,
                     params: Any = None, device_ids: list[str] | None = None, wait_s: float = 10.0,
                     encrypt: bool = False, max_workers: int = 4, jitter_ms: int = 0) -> dict[str, Any]:
        body: dict[str, Any] = {"device_ids": device_ids or [], "wait_s": wait_s, "encrypt": encrypt,
                                "max_workers": max_workers, "jitter_ms": jitter_ms}
        if source is not None:
            body["source"] = source
        if script_id is not None:
            body["script_id"] = script_id
        if params is not None:
            body["params"] = params
        return self._request("POST", f"/groups/{group}/scripts/run", json=body)

    # ---- Agents / JS ----
    def agents(self) -> dict[str, Any]:
        return self._request("GET", "/agents")

    def agent(self, agent_id: str) -> dict[str, Any]:
        return self._request("GET", f"/agents/{agent_id}")

    def call_agent(self, agent_id: str, method: str, params: dict[str, Any] | None = None,
                   *, timeout: float = 30.0) -> Any:
        res = self._request("POST", f"/agents/{agent_id}/call",
                            json={"method": method, "params": params or {}, "timeout": timeout},
                            timeout=timeout + 5)
        return res.get("result", res) if isinstance(res, dict) else res

    def run_script(self, agent_id: str, source: str | None = None, *, script_id: str | None = None,
                   params: Any = None, wait_s: float = 10.0, encrypt: bool = False) -> dict[str, Any]:
        body: dict[str, Any] = {"wait_s": wait_s, "encrypt": encrypt}
        if source is not None:
            body["source"] = source
        if script_id is not None:
            body["script_id"] = script_id
        if params is not None:
            body["params"] = params
        return self._request("POST", f"/agents/{agent_id}/scripts/run", json=body, timeout=wait_s + 15)

    def agent_events(self, agent_id: str, *, event: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if event:
            params["event"] = event
        return self._request("GET", f"/agents/{agent_id}/events", params=params).get("events", [])

    # ---- UI 模板 ----
    def ui_templates(self) -> list[dict[str, Any]]:
        return self._request("GET", "/ui-templates").get("templates", [])

    def save_ui_template(self, name: str, html: str, css: str = "", js: str = "",
                         *, tid: str | None = None, width: int = 720, height: int = 480) -> dict[str, Any]:
        body = {"name": name, "html": html, "css": css, "js": js, "width": width, "height": height}
        if tid:
            body["id"] = tid
        return self._request("POST", "/ui-templates", json=body)

    def get_ui_template(self, tid: str) -> dict[str, Any]:
        return self._request("GET", f"/ui-templates/{tid}")

    def delete_ui_template(self, tid: str) -> dict[str, Any]:
        return self._request("DELETE", f"/ui-templates/{tid}")

    # ---- AI 对话（SSE） ----
    def chat(self, goal: str | None = None, *, template: str | None = None,
             device_id: str | None = None, devices: Any = None, dry_run: bool = False,
             max_steps: int = 12, max_devices: int = 8, max_tokens: int = 0,
             timeout: float = 180.0) -> Iterator[dict[str, Any]]:
        """流式返回事件 dict（type: assistant/tool/answer/done/error/ask_human）。"""
        body: dict[str, Any] = {"dry_run": dry_run, "max_steps": max_steps,
                                "max_devices": max_devices, "max_tokens": max_tokens}
        if goal is not None:
            body["goal"] = goal
        if template:
            body["template"] = template
        if device_id:
            body["device_id"] = device_id
        if devices is not None:
            body["devices"] = devices
        with self._client.stream("POST", "/api/chat", json=body, headers=self._headers(),
                                 timeout=timeout) as r:
            if r.status_code >= 400:
                text = r.read().decode("utf-8", "replace")
                raise PhoneCtlError(r.status_code, text)
            for line in r.iter_lines():
                if not line or not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload:
                    continue
                import json

                try:
                    yield json.loads(payload)
                except Exception:  # noqa: BLE001
                    continue

    def chat_run(self, goal: str | None = None, **kw: Any) -> dict[str, Any]:
        """跑完一次对话，返回 {events, done}。"""
        events = list(self.chat(goal, **kw))
        done = next((e for e in reversed(events) if e.get("type") == "done"), {})
        return {"events": events, "done": done}
