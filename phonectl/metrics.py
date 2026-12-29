"""轻量 Prometheus 文本格式指标（零外部依赖，无 prometheus_client 依赖）。

暴露格式：Prometheus text exposition format 0.0.4（`text/plain; version=0.0.4; charset=utf-8`）。
每个服务独立进程内统计（无跨进程聚合）：
- `phonectl_info{service="control",version="0.1.0"} 1`（gauge）
- `phonectl_uptime_seconds`（gauge，进程内从 `Metrics` 创建起算）
- `phonectl_http_requests_total{method,path,status}`（counter；path 用路由模板如 `/devices/{device_id}/tap`，未匹配路由计为 `unmatched`，避免高基数）
- `phonectl_http_request_duration_seconds_sum/_count{method,path}`（summary，无分位数）

限制（如实）：单进程内存计数（重启清零）；无 histogram 分位数；无自定义业务 gauge（仅 info/uptime/HTTP）；
`/metrics` 端点本身默认不鉴权（与 `/health` 一致，生产由反代/内网隔离）。
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


def _esc_label(v: Any) -> str:
    s = str(v)
    return s.replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", "\\n")


def _fmt_value(v: float) -> str:
    f = float(v)
    if f.is_integer():
        return str(int(f))
    return f"{f:.6g}"


def _label_key(labels: dict[str, Any] | None) -> tuple[tuple[str, str], ...]:
    return tuple(sorted((str(k), str(v)) for k, v in (labels or {}).items()))


def _render_labels(key: tuple[tuple[str, str], ...]) -> str:
    if not key:
        return ""
    return "{" + ",".join(f'{k}="{_esc_label(v)}"' for k, v in key) + "}"


class Metrics:
    """进程内指标注册表（线程安全）。"""

    def __init__(self, service: str, version: str = "0.1.0", *, started_at: float | None = None):
        self.service = str(service)
        self.version = str(version)
        self.started_at = time.time() if started_at is None else float(started_at)
        self._lock = threading.Lock()
        # name -> {labels_key: value}（预置标准 HTTP 指标族，即使尚无样本也输出 HELP/TYPE）
        self._counters: dict[str, dict[tuple[tuple[str, str], ...], float]] = {
            "phonectl_http_requests_total": {},
        }
        # name -> {labels_key: (sum, count)}
        self._summaries: dict[str, dict[tuple[tuple[str, str], ...], list[float]]] = {
            "phonectl_http_request_duration_seconds": {},
        }
        self._gauges: dict[str, dict[tuple[tuple[str, str], ...], float]] = {}
        self._help: dict[str, str] = {
            "phonectl_http_requests_total": "Total HTTP requests handled by phonectl service",
            "phonectl_http_request_duration_seconds": "HTTP request duration in seconds (summary sum/count)",
        }

    # ---- 记录 ----
    def inc(self, name: str, value: float = 1.0, *, labels: dict[str, Any] | None = None,
            help: str = "") -> None:
        key = _label_key(labels)
        with self._lock:
            m = self._counters.setdefault(name, {})
            m[key] = m.get(key, 0.0) + float(value)
            if help:
                self._help.setdefault(name, help)

    def set(self, name: str, value: float, *, labels: dict[str, Any] | None = None,
            help: str = "") -> None:
        key = _label_key(labels)
        with self._lock:
            self._gauges.setdefault(name, {})[key] = float(value)
            if help:
                self._help.setdefault(name, help)

    def observe(self, name: str, value: float, *, labels: dict[str, Any] | None = None,
                help: str = "") -> None:
        key = _label_key(labels)
        with self._lock:
            m = self._summaries.setdefault(name, {})
            agg = m.get(key)
            if agg is None:
                agg = [0.0, 0.0]
                m[key] = agg
            agg[0] += float(value)
            agg[1] += 1.0
            if help:
                self._help.setdefault(name, help)

    def observe_http(self, method: str, path: str, status: str, duration_s: float) -> None:
        labels = {"method": method, "path": path, "status": status}
        self.inc("phonectl_http_requests_total", 1.0, labels=labels,
                 help="Total HTTP requests handled by phonectl service")
        self.observe("phonectl_http_request_duration_seconds", duration_s,
                     labels={"method": method, "path": path},
                     help="HTTP request duration in seconds (summary sum/count)")

    def snapshot(self) -> dict[str, Any]:
        """返回可 JSON 序列化的快照（测试/调试用）。"""
        def _entries(m: dict[tuple[tuple[str, str], ...], float]) -> list[dict[str, Any]]:
            return [{"labels": dict(k), "value": v} for k, v in sorted(m.items())]
        with self._lock:
            return {
                "service": self.service,
                "version": self.version,
                "counters": {n: _entries(m) for n, m in self._counters.items()},
                "gauges": {n: _entries(m) for n, m in self._gauges.items()},
                "summaries": {n: [{"labels": dict(k), "sum": v[0], "count": v[1]}
                                  for k, v in sorted(m.items())] for n, m in self._summaries.items()},
            }

    # ---- 输出 ----
    def render(self) -> str:
        lines: list[str] = []
        with self._lock:
            counters = {n: dict(m) for n, m in self._counters.items()}
            gauges = {n: dict(m) for n, m in self._gauges.items()}
            summaries = {n: {k: list(v) for k, v in m.items()} for n, m in self._summaries.items()}
            helps = dict(self._help)
        uptime = max(0.0, time.time() - self.started_at)

        # info + uptime
        lines.append("# HELP phonectl_info Build info of phonectl service")
        lines.append("# TYPE phonectl_info gauge")
        lines.append(f'phonectl_info{{service="{_esc_label(self.service)}",version="{_esc_label(self.version)}"}} 1')
        lines.append("# HELP phonectl_uptime_seconds Service process uptime in seconds")
        lines.append("# TYPE phonectl_uptime_seconds gauge")
        lines.append(f"phonectl_uptime_seconds {_fmt_value(uptime)}")
        lines.append("# HELP phonectl_service_info Service identity and version")
        lines.append("# TYPE phonectl_service_info gauge")
        lines.append(f'phonectl_service_info{{service="{_esc_label(self.service)}",version="{_esc_label(self.version)}"}} 1')

        for name in sorted(counters):
            samples = sorted(counters[name].items())
            lines.append(f"# HELP {name} {helps.get(name, name)}")
            lines.append(f"# TYPE {name} counter")
            for key, val in samples:
                lines.append(f"{name}{_render_labels(key)} {_fmt_value(val)}")

        for name in sorted(gauges):
            samples = sorted(gauges[name].items())
            lines.append(f"# HELP {name} {helps.get(name, name)}")
            lines.append(f"# TYPE {name} gauge")
            for key, val in samples:
                lines.append(f"{name}{_render_labels(key)} {_fmt_value(val)}")

        for name in sorted(summaries):
            samples = sorted(summaries[name].items())
            lines.append(f"# HELP {name} {helps.get(name, name)}")
            lines.append(f"# TYPE {name} summary")
            for key, agg in samples:
                lines.append(f"{name}_sum{_render_labels(key)} {_fmt_value(agg[0])}")
                lines.append(f"{name}_count{_render_labels(key)} {_fmt_value(agg[1])}")
        return "\n".join(lines) + "\n"


class MetricsMiddleware:
    """纯 ASGI 中间件：记录 HTTP 请求数/耗时；不改变响应，异常也计 500。"""

    def __init__(self, app: Any, metrics: Metrics):
        self.app = app
        self.metrics = metrics

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        method = str(scope.get("method") or "GET")
        status = "500"
        start = time.perf_counter()

        async def send_wrapper(message: dict[str, Any]) -> None:
            nonlocal status
            if message.get("type") == "http.response.start":
                status = str(message.get("status") or "0")
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            status = "500"
            raise
        finally:
            route = scope.get("route")
            template = getattr(route, "path", None)
            path = str(template) if template else "unmatched"
            self.metrics.observe_http(method, path, status, time.perf_counter() - start)


def install_metrics(app: Any, service: str, version: str = "0.1.0", *, path: str = "/metrics",
                    gauge_provider: Callable[[], dict[str, float]] | None = None) -> Metrics:
    """给 FastAPI 应用装上指标中间件与 `/metrics`（Prometheus 文本格式，公开只读）。"""
    from fastapi.responses import PlainTextResponse

    metrics = Metrics(service=service, version=version)
    app.add_middleware(MetricsMiddleware, metrics=metrics)
    app.state.metrics = metrics

    async def metrics_endpoint() -> Any:
        if gauge_provider is not None:
            try:
                for name, val in (gauge_provider() or {}).items():
                    metrics.set(name, val)
            except Exception:  # noqa: BLE001
                pass
        return PlainTextResponse(metrics.render(), media_type=CONTENT_TYPE)

    app.add_api_route(path, metrics_endpoint, methods=["GET"], include_in_schema=False)
    return metrics
