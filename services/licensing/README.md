# services/licensing — 离线 License（Ed25519）

- `license.py`：签发/校验/解码；token `PCL1.<base64url(payload)>.<base64url(sig)>`，签名对象 `PCL1.<payload_b64>`；payload `{v:1,jti,device_code,plan,features,max_concurrency,max_devices,issued_at,expires_at}`；错误码 `bad_format/bad_encoding/bad_payload/bad_key/bad_signature/bad_version/not_yet_valid/expired/device_mismatch/bad_request`。
- CLI：`phonectl license keygen --out-dir ./keys`（私钥 0600）、`license issue --key ... --device-code DEV-1 --plan pro --features android,scripts --days 30 --max-devices 2`、`license verify --token ... --pub ... [--device-code]`、`license inspect --token ...`。
- HTTP（`services/licensing/app.py`，`:8852`）：`GET /health`（`verify_ready/issue_ready/activate_ready/lease_ttl_s`）、`POST /verify {token,device_code?}`、`POST /issue {...}`（仅配置 `PHONECTL_LICENSE_PRIVATE_KEY` 时）；公钥 `PHONECTL_LICENSE_PUBLIC_KEY`（PEM 或文件路径），未配置 503/not_configured fail-closed。
- 在线激活/配额（`store.py` SQLite，`PHONECTL_LICENSE_DB`，租约 TTL `PHONECTL_LICENSE_LEASE_TTL` 默认 120s）：
  - `POST /activate {token, fingerprint, device_code?}` → 验签+设备码 → 检查设备数上限 `max_devices`（按 jti 统计 active 指纹，同指纹幂等 `already_active`）与并发上限 `max_concurrency`（TTL 内其他活跃指纹数）→ 写 `activations` 表；失败返回 `{ok:false, code: device_limit_reached|concurrency_limit_reached|not_activated|...}`
  - `POST /heartbeat {token, fingerprint}` → 刷新 `last_seen_at`（租约续期）；未激活 `not_activated`；并发冲突 `concurrency_limit_reached`；成功返回 `expires_soon`（≤7 天）
  - `POST /deactivate {token?|jti, fingerprint?, device_code?}` → 置 active=0 释放设备槽位
  - `GET /activations/{jti}` → 当前 active 指纹列表
- 验证：`tests/test_licensing.py` 4 个 + `tests/test_licensing_activation.py` 3 个（`store` 控制时钟：同指纹幂等、并发租约过期后可激活、设备数上限 2、停用释放槽位、心跳 live_others 竞争、未激活 `not_activated` 语义；HTTP 全流程与坏 token/设备码不匹配；无公钥 fail-closed）；全量 pytest 294 passed, 1 skipped。
- 未实现：并发租约依赖客户端定期 heartbeat（TTL 过期自动释放）；IP 代理池见 `services/network/README.md`。

## 许可证列表 / 续期 / 吊销（2026-12-23 新增）

- 存储（`store.py` 新表）：`licenses`（`jti` 主键、`device_code/plan/features/max_devices/max_concurrency/issued_at/expires_at/revoked/revoked_at/revoke_reason/renewed_count/last_renewed_at/created_at`）与 `license_events`（jti、action=`issue|renew|revoke`、at、detail）。
- 签发登记：`POST /issue` 成功后自动 `record_license`（`jti` 由 token payload 解析；`IssueIn.jti` 可显式指定）；旧库自动建新表。
- HTTP：
  - `GET /licenses?device_code=&status=&q=&limit=&offset=` → `{ok,total,licenses[]}`；`status`：`active|expiring（≤7天）|expired|revoked`（计算得出，`q` 模糊匹配 jti/设备码/套餐）；无 content 的列表同样返回 features 数组与 `status`。
  - `GET /licenses/{jti}` → `{ok,license,activations,events}`；未知 404 `not_found`。
  - `POST /licenses/{jti}/renew {days?|expires_at?, plan?, features?, max_devices?, max_concurrency?}` → 需服务端配置私钥（否则 503）；`days` 从 `max(当前到期, now)` 起延长（默认 30 天，可给 `expires_at` 二选一）；**保持同一 jti**（已激活设备无需重激活）重签新 token 返回 `{ok,jti,token,license}`；`renewed_count+1`；已吊销 `revoked` 拒绝；参数非法 `bad_request`。
  - `POST /licenses/{jti}/revoke {reason?}` → 标记 revoked、停用该 jti 全部激活（`deactivated` 个数）、记录事件；幂等 `changed=false`；未知 404。
  - `/verify`、`/activate`、`/heartbeat` 对**已吊销 jti** 一律返回 `{ok:false, valid:false, code:"revoked"}`（`/verify` 与 `_verify_token` 都检查）；`/deactivate` 仍可用。
- `store` 为 None 时（未配任何密钥）：`/licenses*` 返回 `{ok:false, code:"not_configured"}`；`/health` 加 `store_ready`。
- Web 管理台新增「许可证列表（/licenses）· 续期 / 吊销」面板：按 device_code / 状态 / 关键字筛选刷新；表格列 jti（截断+悬停全名）、device_code、plan、expires_at、状态徽标、设备/并发、续期次数、操作（续期 / 吊销 / 激活）；续期用工具栏「续期天数」（默认 30）→ 成功后弹 `renewedToken` 框展示新 token；吊销用工具栏「吊销原因」。
- 测试：`tests/test_licensing_registry.py` 3 passed（store 列表/状态/续期基准 max(exp,now)/改套餐配额/吊销停用激活+禁止续期+事件；HTTP issue→list→renew→verify(新 token 同 jti)→revoke→verify/activate/heartbeat 全 revoked；未配置/仅公钥 fail-closed）；`tests/test_licensing_admin.py` 标记更新；真实 headless Chrome E2E（签发→列表出现→续期 7 天→`renewedToken` + renewed_count=1→吊销→状态徽标 revoked→筛选→空态）通过。

## 脚本网络验证最小闭环（2026-12-23 新增）

`services/licensing/script_store.py`（同 `licensing.db` 新表：`script_keys/script_devices/script_sessions/script_nonces/script_blacklist`）+ `services/licensing/app.py` 路由。脚本卡密 → 启动校验 → 在线心跳 → 登出；管理端用 `X-License-Admin-Token`（env `PHONECTL_LICENSE_ADMIN_TOKEN`，未配置管理端点 503 fail-closed）。

- 管理端：`POST /script/keys {script_id, plan?, days?|expires_at?, max_devices?, key?}` → 返回明文卡密 `SK-XXXX-XXXX-XXXX`（只在创建时返回一次，库中只存 `sha256(key)` + 末 4 位 `key_tail`；重复 409 `duplicate_key`）；`GET /script/keys?script_id=`（不含明文/hash，含 `expired`）；`POST /script/keys/{key_id}/revoke {reason?}`（同时停用其全部会话）；`GET /script/sessions?script_id=&active_only=`；`POST /script/blacklist {fingerprint, reason?}` / `DELETE /script/blacklist/{fingerprint}` / `GET /script/blacklist`（拉黑立即停用该指纹会话）。
- 客户端：`POST /script/verify {script_id, license_key, fingerprint, nonce, timestamp?, signature?}` → 校验卡密归属脚本、吊销 `key_revoked`、过期 `key_expired`、黑名单 `fingerprint_blacklisted`、设备数上限 `device_limit_reached`（首次校验把指纹绑定到卡密，`script_devices`）、nonce 10 分钟窗口内重放 `nonce_replayed` → 返回 `{ok:true, session_token, expires_at, ttl_s, key:{key_id,script_id,plan}}`（会话 TTL `PHONECTL_SCRIPT_SESSION_TTL` 默认 300s）；`POST /script/heartbeat {session_token}` 滑动续期（失效码 `session_not_found/session_inactive/session_expired/key_revoked/fingerprint_blacklisted`）；`POST /script/logout {session_token}`。
- 防篡改/防重放：`timestamp` 超出 ±300s → `timestamp_out_of_window`；配置 `PHONECTL_SCRIPT_HMAC_SECRET` 后 `/script/verify` 必须带 `timestamp`+`signature = hex(HMAC-SHA256(secret, f"{script_id}|{fingerprint}|{nonce}|{timestamp}"))`（缺 `bad_request`、错 `bad_signature`）。
- `GET /health` 新增 `script_ready / script_hmac / script_admin_ready / script_session_ttl_s`。
- 测试：`tests/test_licensing_script.py` 3 passed（store：卡密/设备上限/重放窗口/心跳续期与过期/登出/拉黑/吊销/过期卡密/重复卡密；HTTP：管理 token 401/503、verify→replay→device_limit→heartbeat→sessions→blacklist→revoke→logout、HMAC 签名全流程、未配置 fail-closed）。

## Web 管理台（M23）

- **本地启动（管理员机器，不随客户端包分发）**：
  - 启动命令（在仓库根目录，默认密钥目录 `~/.phone-ctl-license/`，端口 `PHONECTL_LICENSE_PORT=8852`、只监听 `127.0.0.1`）：
    ```bash
    PHONECTL_LICENSE_PUBLIC_KEY=$HOME/.phone-ctl-license/license-public.pem \
    PHONECTL_LICENSE_PRIVATE_KEY=$HOME/.phone-ctl-license/license-private.pem \
    PHONECTL_LICENSE_DB=$HOME/.phone-ctl-license/licensing.db \
    .venv/bin/python -m services.licensing.app
    # 浏览器打开 http://127.0.0.1:8852/admin
    ```
  - 需要 `PHONECTL_LICENSE_PUBLIC_KEY`（校验）与 `PHONECTL_LICENSE_PRIVATE_KEY`（签发/续期；不配只能校验/列表，issue/renew 返回 503）；`PHONECTL_LICENSE_ADMIN_TOKEN` 仅脚本卡密管理端点需要。管理台能签授权，**不要打包进客户端、不要暴露公网**（默认只监听本机；对外部署用 `docs/deploy.md` 里的 TLS/反代+鉴权方案）。
  - 这是独立轻服务，桌面客户端包内不包含它（客户端不需要授权即可运行）。
- `GET /admin`（`GET /` 重定向）：`services/licensing/admin.html`（无需管理 token；License token 是 Ed25519 签名凭据，不落页面存储）
- 页面：健康状态徽章（verify/issue/activate 是否配置 + alg/lease_ttl_s）、校验 License、签发（需私钥，新 token 显示一次）、在线激活/心跳、停用、按 jti 查询激活列表、**许可证列表 + 续期/吊销**（见上节）；全部 JSON 结果可展开查看
- 测试：`tests/test_licensing_admin.py` 2 passed（页面/脚本语法/未配置 fail-closed/issue→verify→activate→heartbeat→activations→deactivate 契约）+ 真实 headless Chrome E2E（签发 PCL1 → 校验 valid → 激活 → jti 查激活含 fp-e2e → 停用 changed=true；许可证列表签发→续期→吊销）通过
