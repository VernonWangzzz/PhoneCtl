# 远程 agent（跨机群控 / 云控）

控制面在一台机器（或服务器）起 HTTP 服务；各台带手机的 Mac/主机跑 **出站 WSS** 的 `remote-connect`，
不需要公网 IP、不需要开端口。控制面通过 REST 把调用下发到某台 agent，由其用本地 `AppState` 执行。

```
                 ┌──────────── 控制面（有公网/局域网的机器）────────────┐
  REST/CLI ───▶ │  POST /remote/agents/{id}/call  ──▶ RemoteRegistry    │
                 │  WS  /agent/ws  ◀── 注册/心跳/结果                    │
                 └───────────────▲──────────────────────────────────────┘
                                 │ 出站 WSS（token 校验）
        ┌────────────────────────┴─────────┐
        │ 主机 A：phonectl remote-connect   │  本地设备：iPhone / Android
        │ 主机 B：phonectl remote-connect   │
        └──────────────────────────────────┘
```

## 启动

控制面（`8840`）：

```bash
cd ~/phone-ctl
PHONECTL_TOKEN=your-token .venv/bin/python -m phonectl serve
```

带手机的主机（可用同一个 token，注意 `PHONECTL_DATA` 是各自本地数据目录）：

```bash
.venv/bin/python -m phonectl remote-connect \
  --server ws://<控制面IP>:8840/agent/ws --token your-token --name macbook-pro
```

连上后控制面能看到：

```bash
curl -s -H "X-PhoneCtl-Token: your-token" http://127.0.0.1:8840/remote/agents
# [{"agent_id":"macbook-pro-xxxx","name":"macbook-pro","devices":[...],"connected_at":"..."}]
```

## 远程调用

```bash
# 通用调用（method 与本地 dispatch 同名）
curl -s -X POST -H "X-PhoneCtl-Token: your-token" -H 'Content-Type: application/json' \
  -d '{"method":"observe","params":{"device_id":"<本机设备id>"}}' \
  http://127.0.0.1:8840/remote/agents/<agent_id>/call

# 列该 agent 的设备
curl -s -H "X-PhoneCtl-Token: your-token" \
  http://127.0.0.1:8840/remote/agents/<agent_id>/devices
```

支持的方法：`list_devices`、`observe`、`find`、`tap_text`、`tap_xy`、`swipe`、`type_text`、
`wait_text`、`screenshot`（返回 base64）、`flows_list`、`run_flow`（同步执行完整流程并返回证据 run）。

## 行为与边界

- **鉴权**：WS 连接必须带 `token`（与 `X-PhoneCtl-Token` 同源），错误直接以 1008 关闭；HTTP 全部要求 token。
- **断线重连**：agent 指数退避（1s → 30s）自动重连；断开时控制面把该 agent 的 pending 调用标错并注销。
- **超时**：`/remote/agents/{id}/call` 支持 `timeout`（默认 30s，1–300），超时返回 504；agent 不在线返回 404，agent 内执行失败返回 502。
- **不内建反检测**：只做正常远程驱动；没有代理 IP、没有指纹伪装。
- **真实设备**：本机需已完成 WDA 签名（iOS，`phonectl repair` 可救）或 adb 授权（Android）后，设备才会出现在 `devices` 里。
- **待办补充**：Agent 持久任务队列与 sticky 绑定见 `docs/queue.md`（`/queue/tasks*`）。旧 `remote-connect` 不参与队列派发。
