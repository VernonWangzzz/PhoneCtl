"""OpenAPI 3.1 导出辅助：让控制面契约可被 SDK 生成器直接消费。"""
from __future__ import annotations

from typing import Any

API_DESCRIPTION = (
    "phone-ctl 控制面 API：设备、画面流、流程、录制、AI、Agent RPC v1、远程 agent。\n"
    "所有接口除 `/health`、`/openapi.json`、`/docs` 外需带 `X-PhoneCtl-Token` 头或 `?token=` 查询参数。"
)

OPENAPI_TAGS = [
    {"name": "devices", "description": "设备列表 / 观测 / 截图 / 动作 / 推流"},
    {"name": "flows", "description": "流程列表 / 校验 / 保存 / 运行"},
    {"name": "agents", "description": "Agent RPC v1：设备端 Agent 注册与调用（/agents, /agents/{id}/call）"},
    {"name": "remote", "description": "旧版远程 agent（/remote/agents，/agent/ws）"},
    {"name": "ai", "description": "AI 对话驱动手机（/api/chat SSE）"},
    {"name": "ops", "description": "健康检查 / 运行记录 / 维护"},
]


def decorate_openapi(schema: dict[str, Any]) -> dict[str, Any]:
    paths = schema.get("paths", {})
    for path, item in paths.items():
        if path == "/health":
            tag = "ops"
        elif path.startswith("/agents") or path.startswith("/agent/v2"):
            tag = "agents"
        elif path.startswith("/remote") or path.startswith("/agent/ws"):
            tag = "remote"
        elif path.startswith("/flows") or path.startswith("/record") or path.startswith("/runs"):
            tag = "flows"
        elif path.startswith("/api/chat") or path.startswith("/ai"):
            tag = "ai"
        else:
            tag = "devices"
        for method, op in item.items():
            if isinstance(op, dict):
                op.setdefault("tags", [tag])
    schema["info"] = {**schema.get("info", {}), "description": API_DESCRIPTION,
                      "version": schema.get("info", {}).get("version", "0.1.0")}
    return schema


def export_openapi(app: Any) -> dict[str, Any]:
    """调用 FastAPI 原生 schema 生成后再装饰（注意：若 app.openapi 已替换需自行避免递归）。"""
    base = getattr(app, "_base_openapi", None)
    raw = base() if callable(base) else app.openapi()
    return decorate_openapi(raw)
