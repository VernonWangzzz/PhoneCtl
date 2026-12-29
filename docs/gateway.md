# 控制面 sticky 网关（多副本前置代理）

控制面的设备/Agent 会话/SSE/内存 `AppState` 在进程内；多副本前置一个 sticky 网关，把同一 Agent 的 WS 和
它名下设备的 REST 请求固定路由到同一个上游副本。

```bash
phonectl gateway --upstreams http://127.0.0.1:8840,http://127.0.0.1:8841 --port 8858
# 或 PHONECTL_GATEWAY_UPSTREAMS=...；内置 TLS 同样读 PHONECTL_TLS_CERT/KEY
# 健康与路由表：GET http://127.0.0.1:8858/gateway/health
```

## 路由规则

| 请求 | 路由 |
|---|---|
| 请求头 `X-Sticky-Key` / query `sticky_key` | 原样作 key（`agent:`/`device:` 前缀会先查已学习映射） |
| `/devices/{id}...` | 查 `device:{id}` 映射；未学习过则按 HRW 哈希（rendezvous hashing）选健康上游 |
| `/agents/{id}...` 或 query `agent_id`/`agent` | 查/哈希 `agent:{id}` |
| Agent WebSocket（`/agent/ws`、`/agent/v2/ws`） | 先接客户端第一帧 hello，解析 `agent_id` 和 `devices[]` → 记录 `agent:{id}` 与 `device:{id}` 映射 → 连上游并转发 hello；同 agent 重连固定回同副本 |
| 其他 HTTP | 按 `path:{path}` 的 HRW 哈希稳定到某个健康上游 |

- 上游健康：每 `--health-interval`（默认 5s）GET `<upstream>/health`（超时 `--health-timeout` 默认 1s）；不健康不参与哈希。
- **映射到的上游不健康时**：该 sticky 请求返回 `502 {"detail":"sticky_upstream_unhealthy","key":...}`，**不漂移**到别的副本（避免打到不认识该设备的副本）；全部上游不健康返回 `503 no_healthy_upstream`。
- HTTP 流式透传（SSE/MJPEG 可用），保留请求/响应头（过滤 hop-by-hop 与 content-length），token 原样透传由上游鉴权；响应带 `X-Gateway-Upstream` / `X-Gateway-Route`（`sticky_route`/`hash`）便于排查。
- 依赖均为已有主依赖（httpx、websockets、fastapi/uvicorn），无需新装包。

## 限制（如实）

- 路由/映射表是**单网关进程内存**：网关重启或部署多网关后映射丢失（WS 重连时会重新学习；普通 REST 设备请求在重新学习前按哈希可能打到非归属副本）；接 Redis 共享映射未做。
- **只解决路由，不复制状态**：`AppState`/设备会话/SSE/队列会话仍在各副本内存；无状态化与 Postgres 运行时未落地（见 `docs/postgres.md` 限制）。
- 非 sticky 路径按 `path` 哈希，语义上仍依赖单副本状态（如 `/subcontrols`、`/queue/tasks` 等写接口多副本需共享存储）。
- Agent WS 假设第一帧是 hello JSON（当前 Agent 协议如此）；非 JSON 首帧按路径哈希转发。
- 未做：熔断/重试其他副本、限流、鉴权网关（沿用上游 token）、/metrics 聚合。

## 多网关共享路由（Redis）

- 配置 `--redis-url`（或 `PHONECTL_GATEWAY_REDIS_URL`/`PHONECTL_REDIS_URL`）后，路由表写入 Redis：
  键 `phonectl:gw:route:<key>`（`agent:`/`device:`/`run:`），值 `{"upstream","ts"}`，TTL `--route-ttl`（默认 60s）；
- 网关接收 Agent WS hello 时写 `agent:` + `device:` 路由，WS 存活期间按 `--route-refresh`（默认 15s）续 TTL；HTTP 查找顺序：Redis → 本进程 routes（兼容）→ HRW 哈希；`/gateway/health` 返回 `route_store: redis|memory`；
- 多副本控制面（`PHONECTL_DB_BACKEND=postgres`）配置 `PHONECTL_REDIS_URL` + `PHONECTL_REPLICA_URL` 后：心跳把本副本本地设备写入 `device:<id>` 路由；`AppState.start_run` 写 `run:<run_id>` 路由；网关新增 `/runs/{id}...` 按 `run:` 路由；
- 实测：`tests/test_gateway_redis.py`（真 Redis 7，双网关 + 双副本）：WS 经 gw1 学习、gw2 无本地 routes 仍经 Redis 命中 owner，`/devices/{id}/observe` 与 `/runs/{id}/events` 均 `sticky_route`，停 owner 后 502；`tests/test_cluster_routes.py`（真 PG + Redis）：控制面启动心跳写 `device:dev-r`、跑流程写 `run:<run_id>` 均指向 `PHONECTL_REPLICA_URL`。
- 限制：控制面 `PHONECTL_REPLICA_URL` 必须与网关 upstream 配置一致；路由键 TTL 内仍有效（owner 停机时由健康检查返回 502 不漂移）；未做 Redis SCAN 全量路由展示。

### Redis 路由模式不回退本地 routes

- 之前 `_lookup` 先查 Redis，未命中再读进程内 `routes`；`routes` 无 TTL，owner 下线/路由清理后仍会把请求/WS 重连钉在死副本（sticky_upstream_unhealthy）。
- 现在配置 `--redis-url` 时 `_lookup` 只返回 Redis 结果（未命中→按健康上游 HRW 哈希），本地 `routes` 仅作为 `/gateway/health` 的观测字段；`tools/cluster-smoke.py` 已验证“停 owner→502→清路由→经网关重连存活副本→恢复离线任务”。
- 代价：Redis 不可用/键过期时同 agent 可能临时漂移到其他健康副本（409 守卫仍会拒绝设备越权），需要强 sticky 时请保证 Redis 可用与 TTL 续期（WS 存活期 `--route-refresh` 续租）。

### `/api/chat` 设备路由

- 网关在 HTTP 路由前对 POST 请求体做一次解析：`path == "api/chat"` 时优先取 `X-Device-Id` 请求头 / `?device_id=` 查询参数 / JSON body 的 `device_id`，
  再尝试单设备 `devices` 选择器（字符串单 id、`id:<id>`、`{"mode":"single","device_id":...}`、`{"device_id":...}`、`{"mode":"ids","device_ids":[单个]}`），
  按 `device:<id>` 查共享路由表（未命中则 HRW 按该 key）；随后原样转发同一 body。
- 限制：`devices` 为 `"all"` / `"group:名"` / 逗号多 id / ids 多元素时不是 single，仍按 `path:` 哈希（多设备 chat 跨副本语义不支持）；需要跨副本正确性时显式传 `device_id` 或按设备拆成多次单设备 chat。
