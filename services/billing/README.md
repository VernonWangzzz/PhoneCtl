# services/billing — 计费 / 卡密 / 订单 / 账本（M22）

- `store.py`：SQLite（`PHONECTL_BILLING_DB`，CLI 默认 `data_root/billing.db`）
  - `plans`：`id/name/price_cents/days/max_devices/max_concurrency/max_tasks_per_day/remote_methods/description/active`；内置默认套餐 `starter`(免费/1 设备/1 并发/1000 任务/只读远程)/`pro`(¥99/30 天/5 设备/2 并发/5000 任务/完整方法)/`team`(¥299/30 天/20 设备/5 并发/50000 任务)
  - `cards`：卡密 `PC-XXXX-XXXX-XXXX`（去混淆字符），**库中只存 SHA-256 哈希 + 末 4 位 tail**，明文只在生成时返回一次；支持批次、自定义天数、卡密过期时间、兑换人/时间、备注
  - `orders`：`pending/paid/cancelled/failed/refunded`；`pay_order` 幂等（已支付返回 `order_already_paid`）、非 pending 不可支付、支付成功写账本；`fail_order` 仅 pending→failed；`refund_order` 仅 paid→refunded（写负金额 `order_refunded` 账本；传入 `tenant_store` 时按订单 `granted_days` 从租户 `expires_at` 扣回对应天数，扣到当前之前则立即到期，永久租户/未传 store 不处理；**套餐/配额不回退**）；退款/失败单不可再支付/取消/重复退
  - **支付回调**：`POST /payments/webhook`，头 `X-Billing-Timestamp`（unix 秒，允许偏差 env `PHONECTL_BILLING_WEBHOOK_TOLERANCE` 默认 300s）与 `X-Billing-Signature` = `HMAC-SHA256(PHONECTL_BILLING_WEBHOOK_SECRET, f"{timestamp}.{raw_body}")`（hex）；secret 未配 503 fail-closed；缺/非法 timestamp 400 `bad_timestamp`、过期 400 `timestamp_expired`、签名错 401；payload `{order_id, status:"paid"|"failed", amount_cents?, external_ref?, reason?, event_id?}`；paid 校验金额一致（400 `amount_mismatch`）并调 `pay_order`（订单状态幂等）；failed 调 `fail_order`；已失败/已取消单再 paid 400；`event_id` 去重（重复返回 `duplicate_event`），事件写入 `webhook_events` 表，管理员 `GET /webhook/events` 查看
  - **套餐降级裁剪**：兑换/支付应用套餐后若现有绑定设备数超过新 `max_devices`，按最早绑定顺序保留前面设备并解绑多余设备，结果返回 `trimmed_devices`（同时 `TenantStore.reconcile_limits` 可独立调用；幂等）
  - `ledger`：`card_redeem` / `order_paid`，记录租户、金额（分）、天数、ref、时间
  - 兑换/支付都会把套餐写入租户：`plan`、`max_devices`、`max_concurrency`、`max_tasks_per_day`、`remote_methods`、并把 `expires_at` 从 `max(now, 当前到期)` 累加 `days` 天（UTC 秒）
  - 过期卡密 `card_expired`、不存在 `card_not_found`、重复兑换 `card_already_redeemed`、停用套餐 `plan_unavailable`、未知租户 `tenant_not_found`
- `app.py`：FastAPI 服务（默认 `:8854`，`PHONECTL_BILLING_PORT`；`PHONECTL_BILLING_ADMIN_TOKEN` 未配置时管理端点 503 fail-closed）
  - 管理端 `X-Billing-Admin-Token`：`GET/POST /plans`、`POST /cards/generate`、`GET /cards`、`POST /orders`、`POST /orders/{id}/pay|cancel|refund`、`GET /orders`、`GET /ledger`
  - 支付回调（HMAC）：`POST /payments/webhook`（无需 admin token，仅验签）
  - 租户自助 `X-API-Key`：`POST /redeem {code}`、`GET /me/billing`（租户+订单+账本）
  - 公开：`GET /health`
- 租户到期联动（`services/cloud/tenant_store.py`）：`tenants.expires_at`（epoch 秒，可空=永不过期，旧库自动迁移）；过期后租户 API Key 校验失败（401）、租约申请 `expired`、控制面 403 `tenant_expired`、调度器守卫 `tenant_expired`；兑换/支付续期后恢复

## CLI

```bash
phonectl billing plans
phonectl billing plan-set --plan mini --name 迷你 --price-cents 500 --days 3 --max-devices 2 --max-concurrency 2 --max-tasks-per-day 10
phonectl billing cards-gen --plan pro --count 10 --days 30 --batch 2026Q1   # 明文只打印一次
phonectl billing cards-list --batch 2026Q1 [--redeemed true|false]
phonectl billing redeem --code 'PC-...' --tenant-id t_xxxx
phonectl billing orders --tenant-id t_xxxx
phonectl billing order-create --tenant-id t_xxxx --plan pro
phonectl billing order-pay --order ord_... --external-ref wx-123
phonectl billing order-refund --order ord_... --reason 客户申请
phonectl billing order-cancel --order ord_...
phonectl billing ledger --tenant-id t_xxxx
```

`--db` 覆盖计费库、`--tenant-db` 覆盖租户库（默认 `data_root/` 下）。

## 验证（2026-12-22）

- `tests/test_billing.py` 6 passed：
  - store：默认/自定义套餐/非法 remote_methods；卡密明文一次+脱敏列表；兑换写租户配额/远程方法/到期；重复/不存在/过期/停用/未知租户；续期从原到期累加；到期后 key 失效与租约 `expired`、续期恢复；订单创建/支付/幂等/取消/错误状态/退款/失败；账本（含负金额退款）
  - HTTP：无 admin 503、鉴权 401、套餐/卡密/兑换/订单/账本/`/me/billing` 全流程
  - HTTP webhook/退款：未配置 secret 503、缺/非法 timestamp 400、过期 400、错签/篡改 ts 401、金额不符 400 不改单、paid 成功+重放幂等、已支付单 failed 400、failed 单再 paid 400、未知订单 404、退款仅 paid/重复退 400/401 未授权、event_id 去重与事件列表
  - 套餐降级裁剪：多设备租户兑换低配套餐后保留最早绑定并解绑多余设备（返回 trimmed_devices），超出新上限的绑定被拒；升级不裁剪
  - 退款扣回天数：两笔 30 天订单退第二笔剩 30 天仍有效、再退第一笔立即到期且 key 失效；永久租户/未传 tenant_store 不扣天数
  - CLI：plans/plan-set/cards-gen/cards-list/redeem/order-create/order-pay/order-refund/ledger 子进程全流程
- `tests/test_scheduler_tenant_guard.py` 5 passed（含租户到期 `tenant_expired` 与续期恢复）

## 限制（如实）

- 无真实支付网关对接（`/payments/webhook` 需网关按约定签名回调；订单也可管理员手动确认）；无部分退款/发票/多币种
- 退款不自动回退套餐等级/配额（仅扣回订单授予天数并写负金额账本；套餐降级裁剪只在兑换/支付时触发）
- 卡密无批量导入/作废/查询明文；仅支持一次性兑换
- 计费库与租户库是单机 SQLite；高并发/多机需迁移 PostgreSQL

## Web 管理台（M23）

- `GET /admin`（`GET /` 重定向）：`services/billing/admin.html`，输入 `PHONECTL_BILLING_ADMIN_TOKEN` 连接（存 sessionStorage，请求带 `X-Billing-Admin-Token`）
- 页面：套餐表、卡密生成（明文仅显示一次）/列表/筛选、订单创建/支付/取消/退款、账本、支付回调事件；文本全部 `esc()` 转义，页面不含 token
- 测试：`tests/test_billing_audit_admin.py`（页面/脚本语法/API 契约）+ 真实 headless Chrome E2E（生成卡密 PC-xxxx → 创建订单 pending → 支付 paid → ledger order_paid → 退款 refunded → ledger order_refund）通过
