"""IP 代理池（M22）：HTTP/SOCKS5 代理列表、健康检查、按设备粘性分配、失败自动切换。

设计：
- 配置：env `PHONECTL_PROXIES`（逗号或换行分隔的代理 URL，如 http://user:pass@host:port / socks5://host:port）
  或传入 list；`PHONECTL_PROXY_CHECK_URL` 默认 http://httpbin.org/ip（JSON 含 origin/ip）。
- 选择：`select(device_id)` 优先返回该设备已绑定的健康代理（粘性）；未绑定/已失效则选健康代理中延迟最低者；
  全部不健康时 fail-closed 抛 ProxyPoolError（除非 allow_unhealthy=True）。
- 失败：`report_failure(url, device_id)` 累计失败，达到 max_failures 标记不健康并进入冷却（cooldown_s）；
  设备绑定释放，下次 select 自动切换；`report_success` 清零失败并恢复。
- 健康检查：`check(url)` 实际经代理 GET check_url，记录 exit_ip/latency_ms/last_check；`check_all()` 批量。
- 合规提示：仅使用你获授权的代理出口；遵守目标网站/应用条款与当地法律法规，不用于绕过访问控制或欺诈。
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit


class ProxyPoolError(RuntimeError):
    pass


@dataclass
class ProxyEntry:
    url: str
    healthy: bool = True
    failures: int = 0
    last_check: float | None = None
    latency_ms: float | None = None
    exit_ip: str | None = None
    unhealthy_until: float = 0.0
    error: str | None = None


class ProxyPool:
    def __init__(
        self,
        proxies: list[str] | None = None,
        *,
        check_url: str | None = None,
        timeout: float = 5.0,
        max_failures: int = 2,
        cooldown_s: float = 60.0,
        allow_unhealthy: bool = False,
    ):
        raw = proxies if proxies is not None else self._from_env_list()
        seen: set[str] = set()
        self.entries: dict[str, ProxyEntry] = {}
        for p in raw:
            u = (p or "").strip()
            if not u or u in seen:
                continue
            scheme = urlsplit(u).scheme.lower()
            if scheme not in ("http", "https", "socks5", "socks5h", "socks4"):
                raise ProxyPoolError(f"不支持的代理协议: {u!r}（支持 http/https/socks5/socks5h/socks4）")
            seen.add(u)
            self.entries[u] = ProxyEntry(url=u)
        if not self.entries:
            raise ProxyPoolError("未配置任何代理（设置 PHONECTL_PROXIES 或传入 proxies 列表）")
        self.check_url = check_url or os.environ.get("PHONECTL_PROXY_CHECK_URL", "http://httpbin.org/ip")
        self.timeout = float(timeout)
        self.max_failures = int(max_failures)
        self.cooldown_s = float(cooldown_s)
        self.allow_unhealthy = bool(allow_unhealthy)
        self._assign: dict[str, str] = {}
        self._pending_from: dict[str, str] = {}
        self._rr: int = 0
        self._lock = threading.Lock()
        self.last_switch: dict[str, dict[str, str]] = {}

    @staticmethod
    def _from_env_list() -> list[str]:
        raw = os.environ.get("PHONECTL_PROXIES", "")
        return [x.strip() for x in raw.replace("\n", ",").split(",") if x.strip()]

    @classmethod
    def from_env(cls, **kw: Any) -> "ProxyPool":
        return cls(None, **kw)

    # ---- 状态 ----
    def _available(self, e: ProxyEntry, now: float) -> bool:
        if e.unhealthy_until and now >= e.unhealthy_until:
            # 冷却到期，允许探测恢复（仍算可用候选）
            e.healthy = True
            e.unhealthy_until = 0.0
            e.failures = 0
        return e.healthy

    def list(self) -> list[dict[str, Any]]:
        now = time.time()
        with self._lock:
            out = []
            for e in self.entries.values():
                out.append({
                    "url": e.url, "healthy": self._available(e, now), "failures": e.failures,
                    "latency_ms": e.latency_ms, "exit_ip": e.exit_ip,
                    "last_check": e.last_check, "unhealthy_until": e.unhealthy_until or None,
                    "error": e.error,
                    "devices": [d for d, u in self._assign.items() if u == e.url],
                })
            return out

    def select(self, device_id: str | None = None) -> str:
        now = time.time()
        with self._lock:
            if device_id:
                cur_url = self._assign.get(device_id)
                if cur_url and cur_url in self.entries and self._available(self.entries[cur_url], now):
                    return cur_url
            healthy = [e for e in self.entries.values() if self._available(e, now)]
            if not healthy:
                if not self.allow_unhealthy:
                    raise ProxyPoolError("代理池中没有健康代理（可用 check_all 探测或扩大池子）")
                pick = list(self.entries.values())[self._rr % len(self.entries)]
            else:
                healthy.sort(key=lambda e: (e.latency_ms is None, e.latency_ms if e.latency_ms is not None else 1e9))
                # 延迟已知时选最快；未知延迟按轮询
                if healthy[0].latency_ms is not None:
                    pick = healthy[0]
                else:
                    pick = healthy[self._rr % len(healthy)]
            self._rr += 1
            if device_id:
                old = self._assign.get(device_id) or self._pending_from.pop(device_id, None)
                self._assign[device_id] = pick.url
                if old and old != pick.url:
                    self.last_switch[device_id] = {"from": old, "to": pick.url, "at": str(now)}
            return pick.url

    def bound(self, device_id: str) -> str | None:
        with self._lock:
            return self._assign.get(device_id)

    def httpx_kwargs(self, device_id: str | None = None) -> dict[str, Any]:
        return {"proxy": self.select(device_id), "timeout": self.timeout}

    def report_success(self, url: str, *, latency_ms: float | None = None, exit_ip: str | None = None) -> None:
        with self._lock:
            e = self.entries.get(url)
            if e is None:
                return
            e.healthy = True
            e.failures = 0
            e.unhealthy_until = 0.0
            e.error = None
            if latency_ms is not None:
                e.latency_ms = round(float(latency_ms), 2)
            if exit_ip is not None:
                e.exit_ip = str(exit_ip)

    def report_failure(self, url: str, *, error: str | None = None, device_id: str | None = None) -> None:
        now = time.time()
        with self._lock:
            e = self.entries.get(url)
            if e is None:
                return
            e.failures += 1
            e.error = error
            if e.failures >= self.max_failures:
                e.healthy = False
                e.unhealthy_until = now + self.cooldown_s
            if device_id and self._assign.get(device_id) == url:
                self._assign.pop(device_id, None)
                self._pending_from[device_id] = url

    # ---- 健康检查 ----
    def health_check(self, url: str, *, http_get: Callable[[str, str, float], Any] | None = None) -> dict[str, Any]:
        """经代理请求 check_url 并更新状态；http_get(check_url, proxy_url, timeout) 可注入（测试）。"""
        e = self.entries.get(url)
        if e is None:
            raise ProxyPoolError(f"未知代理: {url}")
        t0 = time.monotonic()
        try:
            if http_get is not None:
                resp = http_get(self.check_url, url, self.timeout)
            else:
                import httpx

                with httpx.Client(proxy=url, timeout=self.timeout) as client:
                    resp = client.get(self.check_url)
            status = getattr(resp, "status_code", 200)
            if status >= 400:
                raise RuntimeError(f"HTTP {status}")
            data = resp.json() if hasattr(resp, "json") else None
            exit_ip = None
            if isinstance(data, dict):
                exit_ip = data.get("origin") or data.get("ip")
            latency = (time.monotonic() - t0) * 1000.0
            now = time.time()
            with self._lock:
                e.last_check = now
                e.latency_ms = round(latency, 2)
                e.exit_ip = str(exit_ip).split(",")[0].strip() if exit_ip else e.exit_ip
                e.healthy = True
                e.failures = 0
                e.unhealthy_until = 0.0
                e.error = None
                return {"url": url, "ok": True, "latency_ms": e.latency_ms, "exit_ip": e.exit_ip}
        except Exception as exc:  # noqa: BLE001
            now = time.time()
            with self._lock:
                e.last_check = now
                e.healthy = False
                e.failures = max(e.failures + 1, 1)
                e.unhealthy_until = now + self.cooldown_s
                e.error = f"{type(exc).__name__}: {exc}"
                return {"url": url, "ok": False, "error": e.error, "latency_ms": None, "exit_ip": None}

    def check_all(self, *, http_get: Callable[[str, str, float], Any] | None = None) -> list[dict[str, Any]]:
        with self._lock:
            urls = list(self.entries.keys())
        return [self.health_check(u, http_get=http_get) for u in urls]
