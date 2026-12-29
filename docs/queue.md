# Agent 持久任务队列与 sticky 设备绑定（断点续跑）

解决两个问题：
1. **断点续跑**：Agent 断线/控制面重启时，已提交的设备任务不丢；Agent `agent_id` 重连（或设备通过 sticky 绑定回到同一 Agent）后自动继续派发。
2. **sticky 路由**：`device_id → agent_id` 绑定持久化（SQLite `agent_bindings`），Agent 离线时也能用 `device_id` 入队；重连后仍派发给同一 `agent_id`。

代码：`phonectl/agents/queue.py`（`TaskQueue` / `QueueWorker` / `process_queue_once`），控制面接线在 `phonectl/server/app.py`。
仅支持 **Agent 协议 v2**（`/agent/v2/ws`，Android Agent 等）；旧 `remote-connect`（`/agent/ws`）不参与队列派发。

## 环境变量

- `PHONECTL_AGENT_QUEUE_DB`：队列库路径（默认 `<data_root>/agent_queue.db`）
- `PHONECTL_AGENT_QUEUE_INTERVAL`：worker 轮询间隔秒（默认 `0.5`；Agent 注册/重连会立即 `wake()` 派发，不等间隔）

## HTTP 接口（全部需 token；仅 master token，租户 API Key 返回 403 `master_only`）

```bash
# 入队（agent_id 或 device_id 至少一个；给 device_id 时优先在线映射，其次 sticky 绑定）
curl -s -X POST -H "X-PhoneCtl-Token: $TOK" -H 'Content-Type: application/json' \
  -d '{"device_id":"dev-1","method":"list_devices","params":{},"timeout_s":30,"max_attempts":3}' \
  http://127.0.0.1:8840/queue/tasks

# 列表/过滤/统计（status=pending|running|done|failed|cancelled，agent_id 过滤，limit/offset）
curl -s -H "X-PhoneCtl-Token: $TOK" 'http://127.0.0.1:8840/queue/tasks?status=pending'
# 详情
curl -s -H "X-PhoneCtl-Token: $TOK" http://127.0.0.1:8840/queue/tasks/<task_id>
# 取消（仅 pending；否则 409）
curl -s -X POST -H "X-PhoneCtl-Token: $TOK" http://127.0.0.1:8840/queue/tasks/<task_id>/cancel
# 重试（仅 failed/cancelled → pending 且 attempts 归零）
curl -s -X POST -H "X-PhoneCtl-Token: $TOK" http://127.0.0.1:8840/queue/tasks/<task_id>/retry
# sticky 设备绑定列表
curl -s -H "X-PhoneCtl-Token: $TOK" http://127.0.0.1:8840/queue/bindings
```

- 入队参数：`method`（必填）、`agent_id` / `device_id`（至少一个；都无法解析 → 400 `agent_unresolved`）、`params`（对象）、`timeout_s`（0.5–600，默认 30）、`max_attempts`（1–10，默认 3）、`delay_s`（0–86400，延迟到期时间）。
- 任务字段：`id, agent_id, device_id, method, params, timeout_s, max_attempts, attempts, status, not_before, created_at, updated_at, started_at, finished_at, result, error, error_code`。
- 列表响应：`{total, tasks, stats:{pending,running,done,failed,cancelled}}`。

## 状态机与重试策略

```
pending --claim--> running --成功--> done
pending --cancel--> cancelled --retry--> pending
running --业务错误(Agent ok=false)--> failed（不重试；error_code=agent 错误码）
running --离线/超时/内部异常--> 未达 max_attempts: pending（指数退避 not_before = now + min(30, 1*2^(attempts-1))）
                             达到 max_attempts: failed（error_code=offline|timeout|internal）
running --控制面重启--> recover_running() 置回 pending（error_code=interrupted，attempts 保留）
```

- 启动即恢复：`create_app()` 创建 `TaskQueue` 后调用 `recover_running()`；worker 作为 FastAPI startup 后台任务启动，shutdown 时停止。
- 派发：worker 只领取 `not_before <= now` 且 `agent_id` 在线的任务（`registry.list_agents()`），单协程串行；Agent 注册/重连时 `QueueWorker.wake()` 立即触发一轮。
- sticky 绑定写入时机：Agent `/agent/v2/ws` hello 注册时，把 `hello.devices[*].id → agent_id` upsert 进 `agent_bindings`（不随断开删除）；入队同时给 `agent_id + device_id` 也会刷新绑定。
- 实测/单测：`tests/test_agent_queue.py` 7 passed —— 入队校验/sticky 解析/延迟/在线过滤/退避与 max_attempts/cancel/retry/recover；HTTP 鉴权与租户 403、未知任务 404、离线入队→重连自动派发完成、业务错误不重试、超时耗尽 failed(timeout)、重启恢复 running→pending 再续跑。`TestClient` 需用 `with TestClient(app)` 触发 startup 才会启动 worker。

## 限制（如实）

- **at-most-once 不保证**：请求已发出但控制面超时，重试可能让 Agent 重复执行副作用（默认 `max_attempts=3`，需要严格单次请设 `max_attempts=1`）。
- 单机 SQLite 单 worker 串行派发；多副本共享同一 DB 文件不安全（与其它存储一致，未做 Postgres/Redis）。
- 业务错误（Agent 返回 `ok=false`）不重试；结果不自动推送给调用方（轮询 `/queue/tasks/{id}`）。
- 不暴露 Prometheus 队列深度指标；无 CLI 封装（用 curl/SDK）；无任务优先级/并发上限/死信过期清理。
- 仅绑定 v2 Agent 协议；`remote-connect`（旧 `/agent/ws`）不支持队列。

## 多副本（Postgres 后端）

`PHONECTL_DB_BACKEND=postgres` 时队列表与 `agent_bindings` 在共享 Postgres：`claim_next` 用 `FOR UPDATE SKIP LOCKED` + 按当前副本在线 Agent 集合（`ANY(%s)`）过滤；每个副本 worker 只领取连接到本副本的 Agent 任务；任意副本入队 `device_id` 都通过共享绑定解析 `agent_id`；Agent 重连到另一副本后 pending 任务由新副本 worker 领取恢复。`tests/test_queue_pg.py`（4 并发 worker 30 任务无重复）与 `tests/test_cluster_queue.py`（跨副本入队/重连恢复）通过。
