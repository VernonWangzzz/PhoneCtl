# services/audit — 跨服务审计日志（M22）

- `store.py`：SQLite（`PHONECTL_AUDIT_DB`，CLI 默认 `data_root/audit.db`），append-only 表 `audit_log`
  - 字段：`id, ts, service, actor_type, actor_id, action, target_type, target_id, result, detail(JSON)`
  - `record(...)` / `query(service, actor_type, actor_id, action, target_id, result, since, until, limit, offset)` / `count(...)`
  - `audit_from_env(service)`：未设置 `PHONECTL_AUDIT_DB` 返回 None（不记录）
  - **不记录 token/api_key/密码**；detail 由调用方控制（中间件只写 status_code/key_id/role）
- `app.py`：审计查询/写入服务（默认 `:8855`，`PHONECTL_AUDIT_PORT`；`PHONECTL_AUDIT_ADMIN_TOKEN` 未配置端点 503 fail-closed）
  - `GET /health`
  - `POST /events`（admin token）：写入一条事件
  - `GET /events`（admin token）：过滤 `service/actor_type/actor_id/action/target_id/result/since/until/limit/offset`，返回 `{total, events}`

## 自动审计接入

在 `PHONECTL_AUDIT_DB` 设置后，以下服务自动用 HTTP 中间件记录**写操作**（GET/HEAD/OPTIONS 不记）：

- **控制面**（`phonectl/server/app.py`，`create_app(..., audit_store=...)` 或 env）：
  - `service=control`，`action=http.<method>`，`target=请求路径`，`result=HTTP 状态码`
  - actor：master → `master/master`；租户 Key → `tenant/<tenant_id>`（detail 带 `key_id/role/status_code`）；未认证/失败 → `anonymous`；detail 不含 URL query/body/凭据
- **云控**（`services/cloud/app.py`）：`service=cloud`；`X-Cloud-Admin-Token` → `admin/cloud-admin`；`X-API-Key` → `tenant_key`；否则 `anonymous`
- **计费**（`services/billing/app.py`）：`service=billing`；`X-Billing-Admin-Token` → `admin/billing-admin`；`/payments/webhook` → `webhook/billing-webhook`；`X-API-Key` → `tenant_key`

## CLI

```bash
phonectl audit list [--db PATH] [--service control] [--actor-type tenant] [--actor-id t_xxx] \
  [--action http.post] [--target-id /devices/x/tap] [--result 200] [--since EPOCH] [--until EPOCH] \
  [--limit 100] [--offset 0]
phonectl audit archive --before-days 30 | --before-ts EPOCH [--out-dir DIR] [--prune] \
  [--hmac-secret S | --sign-key priv.pem] [--key-id ID] [--json]
phonectl audit alerts-check [--db PATH] [--rules '[...]'|rules.json] [--webhook URL] [--no-record]
```

## 归档与防篡改签名（`services/audit/archive.py`）

- `phonectl audit archive --before-days 30 --out-dir DIR [--prune]`：导出 `ts < cutoff`（id 升序）为 `audit-archive-<ts>.jsonl` + 侧车 `*.manifest.json`：
  - manifest：`format=phonectl-audit-archive, version=1, created_at, before_ts, file, count, bytes, sha256, first_id, last_id, min_ts, max_ts, signature:{alg,value,key_id}`（`count=0` 也会生成空文件 + manifest）。
  - 签名优先级：Ed25519（`--sign-key` 或 `PHONECTL_AUDIT_SIGN_KEY_PATH` 私钥 PEM，`key_id=ed25519:<公钥指纹前16位>`）> HMAC-SHA256（`--hmac-secret` 或 `PHONECTL_AUDIT_ARCHIVE_HMAC_SECRET`，`key_id=hmac`）> `alg=none`（未签名，校验返回 `verified=false` 如实标注）。签名对象 = 去掉 `signature` 字段后的规范化 JSON（`sort_keys, separators=(",",":"), ensure_ascii=False`，UTF-8）。
- `--prune`：导出成功写盘后按 id 批量 `DELETE`（每批 500），返回 `pruned` 行数；不加 `--prune` 只导出不删；单次上限 50000 行，达到上限返回 `truncated=true`（stderr 提示再次执行）。
- 校验 `services.audit.archive.verify_archive(path, hmac_secret=...|pub_key_path=...)`：重算文件 sha256 + 比对 `count`/`file` 名 + 验签，返回 `{ok, sha256_ok, count_ok, name_ok, signature_ok, signature_alg, verified, count,...}`；篡改文件内容、manifest 字段或签名字段都会失败；缺对应校验密钥抛 `verify_key_missing`。
- 读取：`iter_archive_events(path)` 逐行 JSONL。

## 告警（`services/audit/alerts.py`）

- 规则（JSON 数组；`--rules` 可传 JSON 文本/文件路径，或环境变量 `PHONECTL_AUDIT_ALERT_RULES`）：
  ```json
  [{"name": "auth_fail", "service": "control", "result": "401", "threshold": 5, "window_seconds": 300, "cooldown_seconds": 300}]
  ```
  过滤字段可选：`service/actor_type/actor_id/action/target_id/result`；默认值 `threshold=5, window_seconds=300, cooldown_seconds=300`（0=不去重）。`name` 必填且唯一，非法规则抛 `AlertRuleError`（`AlertRuleError.code`: `bad_rule/bad_rules/rules_not_found`）。
- 判定：`[now-window, now]` 内匹配事件数 `>= threshold` 触发；冷却期内不重复触发，冷却状态持久化在 `audit_alert_state(rule, last_fired_at)`（重启不丢）；`record=False`（CLI `--no-record`）只评估不读写冷却状态。
- 通知：触发时 POST `{source:"phonectl-audit", checked_at, alerts:[{rule,triggered,count,threshold,window_seconds,since,until,filters}]}` 到 `--webhook`/`PHONECTL_AUDIT_ALERT_WEBHOOK`（超时 3s）；失败不抛异常，在结果 `delivery:{sent,failed,results}` 如实回报（CLI 有失败退出码 1）。
- 服务内自动评估：`services/audit/app.py` 在 `POST /events` 写入后同步评估（配置了规则才做），触发时响应额外带 `alerts:[rule...]`；`/health` 增加 `alerts_enabled/alert_rules/alert_webhook_configured`。评估/通知异常不阻断事件写入。
- 定时评估：外部 cron 调 `phonectl audit alerts-check` 即可（不绑定调度器）；`audit list` 保持不变（恒 JSON）。

## 验证（2026-12-22）

- `tests/test_audit.py` 5 passed：
  - store：写入/倒序查询/各过滤条件/时间窗/分页/`count`
  - HTTP 服务：无 admin 503、错/缺 token 401、写入与过滤、total、分页
  - 控制面中间件：租户 tap 记录 `tenant/<tid>` + key_id/role；未授权写记 `anonymous/401`；master 写记 `master/http.put`；GET 不记录；序列化后无 token/api_key 明文
  - 云控 admin 建租户记录；计费 admin 建订单、未授权 `/redeem` 401、webhook 记 `webhook/200`；GET 不记录
  - CLI `audit list` 过滤/分页/无结果返回 0
- 归档/签名/告警（2026-12-23）：`tests/test_audit_archive_alerts.py` 7 passed（归档导出/verify/count/name/幂等不覆盖；HMAC 签名/错密钥/缺密钥/篡改文件/篡改 manifest；Ed25519 签验/错公钥/缺公钥/缺私钥；规则校验与加载；窗口计数/过滤/冷却持久化/`record=False`；webhook 分发+HTTP 服务同步自动评估+非法规则报错；CLI archive/alerts-check）；本机真实本地 HTTP webhook 实测（2 次 401 触发 → webhook 收到 JSON → 第 3 次冷却抑制不再 POST → 归档 3 条+HMAC verify ok）

## 限制（如实）

- 单机 SQLite，跨机需共享库或集中审计服务；中间件写审计失败静默（不阻塞业务）也无重试队列
- 只记录 HTTP 写请求的元信息，不记录请求体/响应体；内部函数级事件（如租约/Python SDK 调用）未全覆盖
- 归档：本地文件无远端上传/保留策略（清理旧归档靠运维）；单次 ≤50000 行；`verify_archive` 无 CLI 入口（Python API 可用）；归档后 `--prune` 无「归档成功但删除失败」的自动回补（先写盘再删，删除失败会留在库里并报错）
- 告警：仅窗口计数阈值规则，无聚合分组/多条件复合/静默时段；webhook 无重试与签名头，失败只回报一次；`POST /events` 同步评估+POST webhook（最长 3s）会拖慢该请求；无告警历史表（冷却状态只存 last_fired_at，无触发记录列表）

## Web 查询页（M23）

- `GET /admin`（`GET /` 重定向）：`services/audit/admin.html`，输入 `PHONECTL_AUDIT_ADMIN_TOKEN` 连接（`X-Audit-Admin-Token`）
- 页面：按 service/actor_type/actor_id/action/target_id/result 筛选、limit/offset 分页（上一页/下一页）、事件详情 JSON 展开；页面不含 token
- 测试：`tests/test_billing_audit_admin.py` + 真实 headless Chrome E2E（连接→事件列表→按 service=billing 过滤）通过
