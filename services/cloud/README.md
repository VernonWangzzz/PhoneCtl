# services/cloud — 云控多租户（M22）

- `tenant_store.py`：SQLite（`PHONECTL_CLOUD_DB`，CLI 默认 `data_root/tenants.db`）
  - `tenants`：`id/name(唯一)/plan/max_devices/max_concurrency/max_tasks_per_day/created_at/disabled`
  - `api_keys`：仅存 SHA-256 哈希与 `key_id/key_prefix`；Key 格式 `pck_<key_id>_<secret>`，明文只在创建时返回一次；角色 `admin/operator/viewer`，`scopes` 为列表；支持吊销（`revoked_at`）与租户停用后失效
  - `usage`：按 UTC 日累计 `tasks/device_seconds`；`check_task_allowed` 按 `max_tasks_per_day`（0=不限）检查；记录已超限时 `allowed=false`、`remaining=0`
- `app.py`：FastAPI 服务（默认端口 8853，`PHONECTL_CLOUD_PORT`）
  - env `PHONECTL_CLOUD_ADMIN_TOKEN` 未配置时管理端点 503 `cloud_admin_not_configured`（fail-closed）
  - 管理端（`X-Cloud-Admin-Token`）：`POST/GET /tenants`、`GET/PATCH/DELETE /tenants/{id}`、`POST/GET /tenants/{id}/keys`、`DELETE /keys/{key_id}`、`GET /tenants/{id}/usage`
  - 租户自助（`X-API-Key`）：`GET /me`、`POST /usage/report {tasks?, device_seconds?}`（tasks>0 超配额返回 429 `{detail:{code:"quota_exceeded", used, limit, requested, remaining}}`）
  - 公开：`GET /health {ok, admin_ready, db, version}`

## CLI

```bash
phonectl tenant create --name "客户A" --plan team --max-devices 4 --max-concurrency 2 --max-tasks-per-day 100
phonectl tenant list
phonectl tenant key-create --tenant-id t_xxxx --role operator --scopes devices,flows,ai
phonectl tenant keys --tenant-id t_xxxx
phonectl tenant verify --key 'pck_...'
phonectl tenant revoke --key <key_id>
phonectl tenant usage --tenant-id t_xxxx
phonectl tenant update --tenant-id t_xxxx --max-tasks-per-day 50 [--disabled]
phonectl tenant delete --tenant-id t_xxxx
```

## 验证（2026-12-22）

- `tests/test_tenants.py` 3 passed：
  - store：租户 CRUD/重名/非法参数；Key 创建/明文只返回一次/哈希不列出/校验/吊销/错误角色/未知租户；租户停用后 key 失效、恢复可用；用量累计与跨日独立、配额边界（3+2 通过、3+3 拒绝、超限 allowed=false）；删租户级联
  - HTTP：无 admin token 503；错误/缺失 admin token 401；租户创建/PATCH/404；Key 创建/列出不含明文/404/坏角色 400；租户 `/me` 401/200；`/usage/report` 200 与超配额 429、device_seconds 不受任务配额阻塞；吊销 key 后 401；停用租户后 401；删除租户
  - CLI：create/list/key-create/verify/revoke/usage/delete + 非法创建返回非 0
- 说明：以上为 2026-12-22 首版记录；租户 API Key 接入控制面、设备/流程/脚本隔离与并发/设备配额实时拦截已落地（见下节「控制面接入」），计费/卡密见 `services/billing`。仍未做：Postgres/Redis 多 worker、Agent 网关 sticky 路由、队列断点续跑、脚本仓库灰度/回滚、Prometheus/Helm/TLS 反代。

## 控制面接入（2026-12-22 更新）

- 租户 Key 现已接入 `phonectl` 控制面鉴权（`phonectl/server/app.py`）：
  - 设置 env `PHONECTL_TENANT_DB`（或 `PHONECTL_CLOUD_DB`）指向租户库，或 `create_app(..., tenant_store=...)` 注入
  - 传输：`X-API-Key: pck_...`、`?api_key=pck_...`，或 `X-PhoneCtl-Token: pck_...`；master token 行为不变
  - `GET /devices` 仅返回该租户绑定的设备；`/devices/{id}/...` 与 `/agents/{id}/...` 对未绑定 id 返回 403 `device_forbidden`；`GET /agents` 列表也按绑定过滤
  - 角色：`viewer` 仅允许 GET/HEAD/OPTIONS，写操作 403 `readonly_role`
  - scopes（Key 的 scopes 为空=不限制细粒度）：`/devices`、`/ui-templates` 需 `devices`；`/flows`、`/runs` 需 `flows`；`/agents*` 需 `scripts`；缺失返回 403 `missing_scope:<scope>`
  - `GET /agents` 已向租户开放（scope `scripts`）：列表按租户绑定设备过滤；`/agents/{id}/...` 仍逐个校验归属
  - **远程节点 `/remote*` 已按租户隔离开放（scope `scripts`）**：`remote_agents` 表绑定远程 agent（`POST/GET /tenants/{id}/remote-agents`、`DELETE /tenants/{id}/remote-agents/{agent_id}`，CLI `tenant bind-remote|unbind-remote|remote-agents`；`GET /me` 返回 `remote_agents`）；`GET /remote/agents` 只列出绑定节点且 `devices` 按租户绑定设备过滤；`/remote/agents/{id}/call|devices` 对未绑定节点 403 `remote_agent_forbidden`；call 参数含 `device_id`/`device`/`device_ids` 越权 403 `device_forbidden`；**方法白名单**：优先使用租户级 `remote_methods`（`tenants.remote_methods`，cloud `POST/PATCH /tenants` 字段 / CLI `tenant set-remote-methods --methods a,b`；`null` 回退默认），其次 env `PHONECTL_TENANT_REMOTE_METHODS`，最后默认只读 `list_devices/observe/find/wait_text/screenshot/flows_list`；写类方法（如 `tap_xy/swipe/type_text/run_flow`）未在名单内返回 403 `remote_method_forbidden`；未知方法名配置返回 400 `bad_remote_methods`；**远程 call 占用租户并发租约**（与其它端点共享 `max_concurrency`，超限 429，异常/结束 finally 释放）
  - `/ui-templates*` 已加鉴权并向租户隔离（scope `devices`）：租户模板存放在 `data_root/tenants/<tid>/ui_templates/<id>.json` 与 master 隔离；无 token 401，viewer 只读，master 行为不变（原无鉴权）
  - `/groups*` 已向租户开放（scope `devices`；`/groups/{g}/scripts/*` 需 `scripts`）：租户分组与别名存放在 `data_root/tenants/<tid>/groups.json` 与 master 完全隔离；保存分组/追加/群控 `device_ids` 含非绑定设备 403 `device_forbidden`；按名读取租户保存分组时自动过滤已解绑设备；群控 actions/run/scripts 仅作用于绑定设备
  - `/api/chat` 已向租户开放（scope `ai`）：`device_id` 与解析后的 `devices` 选择器（含 `all`）必须全部属于租户，否则 403 `device_forbidden`
  - `/schedules` 已向租户开放（scope `ai`）：租户任务存储名使用 `tenant-<tid>-<name>` 命名空间（GET 自动过滤并还原短名，DELETE/RUN 只能操作本租户前缀）；`devices` 选择器在创建时解析为明确绑定 id（`all`/`None` → 全部绑定设备，`group:` 拒绝），flow 定时任务必须给绑定的 `device_id`；master 仍用原名管理全部
  - `/flows*` 已向租户开放（scope `flows`）：租户流程固定存放在 `data_root/tenants/<tid>/flows.json`，**禁止自定义 `flows` 路径**（400，防路径穿越/越权读写）；`/flows/{name}` 与 `/flows/save` 返回 `path:"tenant"`；租户初始无文件时 `GET /flows` 返回空列表
  - `/flows/{name}/run` 与 `/groups/{g}/run` 对租户强制设备归属与租户流程库；`/runs/{run_id}`、`/runs/{run_id}/events`、`/runs/{run_id}/report.md` 校验运行所属设备属于租户（否则 403 `device_forbidden`，无 handle 403/404）；租户 flow 定时任务的 `flows` 强制指向租户流程文件，传自定义路径 400
  - 设备归属管理：cloud 服务 `POST/GET /tenants/{id}/devices`、`DELETE /tenants/{id}/devices/{device_id}`；CLI `phonectl tenant bind-device|unbind-device|devices`；`GET /me` 返回绑定设备列表
  - **设备配额**：`bind_device` 强制 `max_devices`（同设备幂等不占名额；超限 `TenantError device_limit`，cloud HTTP 返回 409 `device_limit: ...`，CLI 返回非 0；解绑释放名额）
  - **并发配额（控制面实时拦截）**：租户 Key 调用 `/flows/{name}/run`、`/api/chat`、`/schedules/{name}/run`、`/groups/{g}/run|actions|scripts/run|scripts/stop` 时获取 **SQLite 并发租约**（`leases` 表，跨进程/多 worker 共享，TTL 默认 900s，env `PHONECTL_TENANT_LEASE_TTL`）；达到 `max_concurrency` 返回 429 `{detail:{code:"concurrency_limit_reached", limit, active}}`；flow run 在 `RunHandle.done` 后释放（watcher 线程），chat 在 worker 结束时释放，群控/脚本/立即执行在 `finally` 释放；master 不受限
  - **调度器并发租约**：独立 `phonectl schedule start`（及直接 `fire_schedule`）执行 `tenant-<tid>-*` 任务前也获取同一 SQLite 租约（`kind=schedule`），成功执行后在 `finally` 释放；与 `phonectl serve` 共享配额上限；控制面 `/schedules/{name}/run` 已持有控制租约时传 `skip_lease=True` 避免重复占用
  - 说明：租约持久化在 SQLite，进程崩溃后由 TTL 自动过期清理；**自动续租已接入**：`LeaseKeeper` 后台线程按 `ttl/3` 周期 `renew_lease`，用于控制面持有租约期间（flow watcher/chat/群控/立即执行）与调度器 `fire_schedule` 执行期间；长任务超过 TTL 不会被他人抢占；释放时停止续租线程
  - **录制隔离**：`/record/*` 向租户开放（scope `devices`，viewer 只读）；每个租户独立 `Recorder` 实例（内存，与 master 互不串扰）；租户录完保存进租户 `flows.json`（`path:"tenant"`），不再写服务器 `profiles_dir`；录制流程名白名单 `[A-Za-z0-9_-中文]{1,64}`（master 同样校验，修复 `profiles_dir/<name>.json` 路径穿越），保存前 `parse_flow` 校验
  - **定时执行二次校验（独立 `phonectl schedule start` 与控制面立即执行）**：任务名以 `tenant-<tid>-` 开头的租户任务，`fire_schedule` 在执行前用租户库复核：租户存在且未停用、flow 任务的 `device_id` 仍绑定、AI 任务只接受显式设备 id 且全部仍绑定（`all`/`group:` 拒绝）、按 UTC 日检查 `max_tasks_per_day` 并计 1 次任务（超限 `quota_exceeded`）；未设置 `PHONECTL_TENANT_DB`/`PHONECTL_CLOUD_DB` 时 fail-closed 返回 `tenant_store_required_for_tenant_schedule`；master 任务不受影响
  - **租户到期（billing 联动）**：`tenants.expires_at`（epoch 秒；可空=永久；旧库自动迁移）；过期后租户 Key 校验 401、租约/调度守卫返回 `expired`/`tenant_expired`、控制面 403 `tenant_expired`；由 `services/billing` 卡密兑换/订单支付按天续期（见 `services/billing/README.md`）
- 测试：`tests/test_control_tenant_auth.py` 12 passed（…含租户级 remote_methods 覆盖 env/默认、清空回退、master 不受限）；`tests/test_tenants.py` 9 passed（含 remote_methods 配置 store/HTTP/CLI）；`tests/test_scheduler_tenant_guard.py` 5 passed（…含租户到期 `tenant_expired` 与续期恢复）；`tests/test_billing.py` 4 passed

## 安全注意

- API Key 只显示一次，库中只有哈希；管理 token 只经 env 提供，不要入库。
- 该服务默认绑定 127.0.0.1；对外暴露请置于 TLS 反向代理后并限制管理端来源。

## Web 管理台（M23）

- `GET /admin`（`GET /` 重定向）：单页管理界面 `services/cloud/admin.html`（无外部 CDN 依赖）
- 顶部输入管理 Token（`PHONECTL_CLOUD_ADMIN_TOKEN`，存 sessionStorage，请求带 `X-Cloud-Admin-Token`）；连接后加载租户列表
- 功能：新建/删除租户、选择租户、修改套餐/设备上限/并发/任务日配额/禁用/远程方法、创建/吊销 API Key（新 Key 仅创建时显示一次完整 `pck_...`）、绑定/解绑设备、绑定/解绑远程节点、查看用量与配额
- 安全：页面本身公开但不含 token；所有数据 API 仍需管理 token（403/401）；`/health` 公开显示 `admin_ready`；文本渲染全部 `esc()` 转义
- 测试：`tests/test_cloud_admin.py` 3 passed（页面/重定向/不泄露 token、内联脚本 `node --check`、UI 依赖 API 契约）；真实 headless Chrome E2E 实测（连接→创建 e2e-team→建 Key `pck_...`→绑设备 dev-e2e→绑远程 rem-e2e→刷新用量→保存修改），并通过管理 API 复核持久化成功
