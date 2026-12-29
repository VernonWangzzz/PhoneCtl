# 控制面多副本集群（Postgres + Redis）

> 结论先说：以下是「可工作的 sticky 多副本」而非「完全无状态 HA」。共享状态见 `phonectl/cluster/`，
> 仍留在副本进程内的部分明确写在「限制」里，部署/运维时不要按全无状态假设。

## 组件

| 组件 | 作用 | 必需 |
|---|---|---|
| Postgres 16 | 双后端业务库 + presence（副本/Agent/设备归属/run 归属）+ run_events 共享事件总线 | 是（多副本必须 `PHONECTL_DB_BACKEND=postgres`） |
| Redis 7 | 调度器 leader 锁 + 网关共享路由表 `phonectl:gw:route:{agent|device|run}:<id>` | 是（多副本） |
| 控制面副本 ×N | `phonectl serve`，`PHONECTL_REPLICA_ID` 唯一、`PHONECTL_REPLICA_URL` 与网关 upstream 一致 | 是（≥2） |
| 网关 | `phonectl gateway --upstreams http://a:8840,http://b:8840 --redis-url ...`：HTTP/WS sticky 路由 + 健康检查 | 是（多网关可共享 Redis 路由） |
| 调度器 | 仅 Redis leader 运行 APScheduler；心跳 tick 抢/续租，失租约自动 shutdown 降级 | 可选（每个副本可都开，只有 leader 跑） |

## 快速启动（参考栈）

```bash
export PHONECTL_TOKEN=change-me PHONECTL_POSTGRES_PASSWORD=change-me
docker compose -f docker-compose.cluster.yml up -d --build
# 控制面 8840/8841（可用 PHONECTL_CONTROL_A_PORT/B_PORT 覆盖），网关 8860（PHONECTL_GATEWAY_PORT）
```

参考栈只包含 postgres/redis/control-a/control-b/gateway；Dockerfile 已安装 `.[postgres]`（psycopg）以支持 PG 后端；本机已用该 compose 实际起栈实测（18840/18841/18860 端口覆盖）：5 服务全 healthy，网关 WS hello 学到的 agent/device 路由指向 control-a，另一副本 `/cluster/status` 可见在线 Agent 与设备归属，`/metrics` 有 `phonectl_cluster_replicas 2`；cloud/billing/audit/market/licensing/vision 等业务服务未纳入，
多副本控制面需要它们时按 `docs/deploy.md` 另行部署并让各服务共享 Postgres（`PHONECTL_DB_BACKEND=postgres` + DSN）。

## 端到端验收

```bash
PHONECTL_TEST_POSTGRES_DSN=postgresql://phonectl:pass@127.0.0.1:55432/phonectl \
PHONECTL_TEST_REDIS_URL=redis://127.0.0.1:56379 \
python tools/cluster-smoke.py --json
```

脚本会起两副本 + 网关并检查：副本 health、网关 `/gateway/health`（route_store=redis、两上游健康）、`/cluster/status`
副本数=2、Agent 经网关 WS hello 后网关学习路由并写 Redis、另一副本 presence 看到在线 Agent 与设备归属、跨副本队列任务单次执行、
跨副本 SSE（start/step/done）、共享配额跨副本 429、停 owner 后 sticky 网关 502（不漂移）、清理旧路由后经网关重连到存活副本并恢复离线期间入队任务、`/metrics`
集群 gauge。脚本启动前清理 Redis `phonectl:gw:route:*` 残留键；不清 presence 表（共享库可能残留 TTL 内旧记录，建议用独立 schema/库）。
`tests/test_cluster_*.py` / `test_gateway_redis.py` 分别覆盖 SSE、配额、队列、网关故障、owner 下线 502、重连恢复等细节；
CI 的 `integration` job 配置了真实 Postgres 16 + Redis 7 service 容器并运行全量 pytest + 该 smoke 脚本。

## 关键行为

- 归属守卫：`/devices/{id}*`、`/agents/{id}*` 打错副本返回 409（含 `owner_replica`/`owner_url`）；网关 sticky 命中归属副本，
  owner 不健康返回 502 不漂移。Redis 路由模式下网关查找只以 Redis 路由表为准（本地 `routes` 仅供 `/gateway/health` 展示），
  路由过期/清理后按健康上游 HRW 兜底（Agent 重连可落到存活副本）。
- 跨副本 SSE：`/runs/{run_id}/events` 本地无 handle 时查 `run_ownership`，订阅 `run_events`（附 `PHONECTL_EVENT_POLL_MS` 轮询间隔，默认 100ms）。
- 共享配额：租户租约存 Postgres（`FOR UPDATE`）；集群模式下没有 `tenant_store` 直接 503 `cluster_quota_store_required`，不退回进程内配额。
- 队列：`queue_tasks` 共享，`claim_next` 按本副本在线 Agent 过滤（PG `FOR UPDATE SKIP LOCKED`）；任意副本入队 `device_id` 走共享绑定，Agent 重连到别的副本由新副本 worker 恢复 pending。
- 备份/迁移：`phonectl db backup|restore`（PG 逻辑 zip）、`phonectl upgrade --migrate --postgres`（先 PG 备份再建表/补列）。
- 指标：`/metrics` 暴露 `phonectl_cluster_enabled/replicas/agents_online/device_owners`。

## 限制（如实）

- `/devices/{id}/stream`、`/agents/{id}/events/stream`、录制（Recorder）、`/api/chat`、`FramePump`、本地直连设备句柄仍在副本进程内：依赖 sticky/归属副本，**不是跨副本 HA**，owner 挂掉后不会自动转移。
- 多副本部署要求设备通过 Agent WS 接入，或同一本地设备只被一个副本独占使用（不做跨副本 USB 围栏）；同一本地设备不要被两个副本同时注册。
- 反向代理/TLS 终止仍需逐副本按 `docs/deploy.md` 配置；网关不做 TLS 终止（由前置反代处理）。
- 未做：LISTEN/NOTIFY 替代轮询、run_events 自动清理、集群级配额动态调整、跨副本录制/流迁移、数据库在线双写迁移（需停机窗口 + 备份/校验）。

## 录制 / 聊天 / 流在多副本下的语义

- **录入/录制**：`PHONECTL_DB_BACKEND=postgres` 时录制状态与步骤写入共享表 `record_sessions(scope, active, steps, updated_at)`
  （范围 `master` / `tenant:<tid>`）。`/record/start`、`/record/status`、`/record/stop` 可在任意副本调用，
  `/devices/{id}/tap|tap-text|swipe|type|observe` 无论由哪个副本执行动作，只要设置过 start 都会追加到同一 scope；
  `record()` 用 `SELECT ... FOR UPDATE` 串行化，录制写失败不影响设备动作。SQLite 单机保持进程内 `Recorder`。
  共享配置（2026-12-23 起）：postgres 集群模式下 flows / groups（含 aliases）/ profiles 通过 `config_files(namespace, path, content, updated_at)`
  存共享库；`/record/stop` 生成的 flow 写入共享 flows（master 另写 profiles/<name>.json），任意副本 `/flows` 可见。
  SQLite 单机仍使用本地 `profiles/flows.json` / `groups.json` / `profiles/*.json`（原行为不变）。
  限制：模板/图片等二进制资源仍在本地或共享卷；`config_files` 并发写为 last-write-wins；自定义 `flows` 路径在共享模式按路径字符串分 key（各副本需用相同路径）。
- **`/api/chat` 路由**：网关从请求体 JSON `device_id`、`X-Device-Id` 请求头或 `?device_id=` 查询参数提取设备，
  并支持**单设备选择器**：`devices` 为字符串单 id / `id:<id>` / `{"mode":"single","device_id":...}` / `{"device_id":...}` /
  `{"mode":"ids","device_ids":[单个]}`；按 `device:<id>` Redis 路由到 owner 副本。`devices` 为 `"all"` / `"group:名"` / 逗号多 id /
  ids 多元素 / dict mode=all|group 时仍按路径哈希，可能落到非 owner 副本（多副本部署请用单设备或显式 `device_id`）。
- **流与 Agent 事件**：`/devices/{id}/stream` 与 `/agents/{id}/events/stream` 依赖网关 sticky 路由；owner 故障时旧连接断开，
  Agent 通过网关重连到新副本（hello 更新 Redis `agent:`/`device:` 路由）后新连接恢复。**不是无缝 HA**：
  未做视频帧中继/跨副本帧共享、未做 agent 事件环持久化/共享、未做 `/api/chat` SSE 断点续跑或 LLM 中断恢复。
- 验收：`tools/cluster-smoke.py` 含 `recording_cross_replica` 步骤；`tests/test_cluster_recorder.py`、`tests/test_shared_recorder.py`、
  `tests/test_gateway.py`（`/api/chat` body/query/header 路由）验证。

## 共享配置（flows / groups / profiles）

- 启用条件：`PHONECTL_DB_BACKEND=postgres`（presence 同库）；表 `config_files(namespace, path, content, updated_at)`，
  `ON CONFLICT` 覆盖写，`updated_at` 记录时间；命名空间：`flows`（`master` / `tenant:<tid>` / `path:<自定义绝对路径>`）、
  `groups`（`master` / `tenant:<tid>`，结构同 `groups.json`）、`profiles`（`<name>.json`）。
- 接口行为：`/flows*`（列表/读取/保存/运行、分组 `group_run`）与 `/groups*`、`/devices/{id}/alias`、`/record/stop` 在集群模式读写共享表；
  两台副本实测（`tests/test_cluster_flows.py`）：A 保存 flow → B 可读可改可运行；A 建组/改别名 → B 可见；B 执行分组动作命中共享组；删除同步。
- 限制（如实）：仍无版本冲突检测（last-write-wins）；模板/图片等二进制不共享；SQLite 单机与 CLI 仍本地文件；
  `profiles` 只有 `/record/stop` 写入，尚无独立 profiles 读取 API；`ui-templates`（H5 JSON 模板）已走 `config_files(namespace="ui_templates")` 共享（`/ui-templates*` 任意副本可读写）；定时任务 flow：集群模式创建 `/schedules` 时记录 `flows = "cfg:<key>"`（共享 ConfigStore flows key），调度器触发时 `fire_schedule` 从 ConfigStore 读取共享 flows 运行（不依赖本地文件；参见 `phonectl/scheduler/ai_task.py::_load_cfg_flows`）。
