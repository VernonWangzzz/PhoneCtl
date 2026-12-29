# MCP 对接

`phonectl mcp` 在本机起一个 **streamable-http** MCP server（默认 `127.0.0.1:8841`，路径 `/mcp`）。

## 配置（Cursor / Claude / Hermes 通用）

```json
{
  "mcpServers": {
    "phone-ctl": {
      "type": "streamable-http",
      "url": "http://127.0.0.1:8841/mcp",
      "headers": { "X-PhoneCtl-Token": "<PHONECTL_TOKEN 或 var/token>" }
    }
  }
}
```

启动：

```bash
cd ~/phone-ctl
PHONECTL_TOKEN=your-token .venv/bin/python -m phonectl mcp
# 另开一个终端起 HTTP 控制面（设备墙）：.venv/bin/python -m phonectl serve
```

> 只绑 `127.0.0.1`；不要把端口直接暴露到公网。

## 工具列表（19 个）

| 工具 | 参数 | 说明 |
|---|---|---|
| `devices_list` | — | 已连接设备（id/platform/state/name） |
| `list_devices` | `devices?` | 设备目录（含 alias/selected）与已保存分组/别名；多设备任务先用它 |
| `observe` | `device_id, include_image=false` | 节点树 + 可见文本 + 截图路径 + 视口；`include_image=true` 同时返回截图图片（模型可直接看图） |
| `observe_many` | `devices?` | 并发读取多台屏幕（screen_text / 节点数 / 视口）；只读 |
| `find` | `device_id, target, by="auto"` | 定位（tree→ocr→template→vlm），返回归一化 bbox / 来源 / 置信度 |
| `tap_text` | `device_id, target, by="auto", dry_run=false` | 定位后点按；定位失败报错且不触碰设备；`dry_run=true` 只定位返回 planned |
| `tap_text_many` | `target, by="auto", devices?, dry_run=false` | 多台按文字点按；任一台定位失败不盲点并返回该台 error |
| `broadcast_action` | `action(tap/swipe/type/press), ...坐标/文本/键, devices?, dry_run=false, jitter_ms` | 多台广播同一动作 |
| `tap_xy` | `device_id, x, y, norm=True, dry_run=false` | 坐标点按（norm=True 为 0..1） |
| `swipe` | `device_id, x1..y2, duration_ms, norm, dry_run=false` | 滑动 |
| `type_text` | `device_id, text, dry_run=false` | 输入文本（先点中聚焦输入框） |
| `wait_text` | `device_id, text, timeout=6` | 有界轮询等待文案出现 |
| `run_flow` | `flow_name, device_id?, vars?, flows?, wait=False` | 跑流程；`wait=True` 同步返回结果 |
| `run_status` | `run_id` | 查询异步 run |
| `flows_list` | `flows?` | 可用流程 |
| `screenshot` | `device_id` | 截屏落盘，返回路径 + 截图图片内容 |
| `record_start` | — | 开始录制 |
| `record_stop` | `name?` | 停止录制并落盘 `profiles/<name>.json` |
| `runs_diff` | `a, b` | 对比两次 run 的步骤覆盖/结果变化 |

多设备 `devices` 选择器：`{mode:'all'}` / `{mode:'group',name:'分组名'}` / `{mode:'ids',device_ids:[...]}` /
`{mode:'single',device_id:'...'}`，也接受字符串 `all` / `group:名` / `id1,id2`；省略时仅当**只连一台设备**才默认选中它，多台会返回
`{"ok":false,"error":"...请用 devices 选择器指定目标"}`（不抛异常）。

## 示例：用 curl 走一遍

```bash
TOKEN=your-token
curl -s -X POST http://127.0.0.1:8841/mcp \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"smoke","version":"0.1"}}}'
# 响应头里有 mcp-session-id，后续 tools/list、tools/call 带上它
```

## 注意

- 控制面/Agent 服务在 2026-12-24 起对 `X-PhoneCtl-Token`（或 `?token=`）**强制校验**：设置 `PHONECTL_TOKEN` 后无 token 请求返回 401；不设置时保持旧行为（不鉴权）。
- 设备同一时刻只允许一个 run（`DevicePool` 独占 lease）；并发请用 `phonectl fanout` 或 HTTP `/flows/{name}/run`。
- `tap_xy` / `swipe` 的归一化坐标是 0..1（相对当前视口），与 `observe` 返回的 `width/height` 对应。
- 写工具（`tap_xy/swipe/type_text/tap_text` 及多设备变体）支持 `dry_run=true`：只定位/规划，不触碰设备。
