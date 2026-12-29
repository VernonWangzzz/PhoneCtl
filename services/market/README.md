# services/market — 脚本市场最小闭环（M23 商业化）

SQLite 存储（`store.py`）+ FastAPI 服务（`app.py`，默认 `127.0.0.1:8856`）+ CLI `phonectl market`。
闭环：**上传（pending）→ 审核 approve/reject → 公开列表/下载（计数）→ 发布新版本（重新 pending）**。

## 数据与状态

- `listings`：`id`（`l_<8hex>`）、名称、描述、分类、当前版本、内容、文件名、语言、`sha256`、价格（分）、作者、状态 `pending|approved|rejected`、拒绝原因、下载次数、审核人/时间
- `listing_versions`：每次上传/新版本的 `(version, content, sha256, changelog, created_at)`，同一 listing 版本号唯一
- `downloads`：每次下载记录 `(listing_id, actor, ts)`
- 校验：名称 `1..64` 中文/字母/数字/空格/._-；版本 `^[0-9A-Za-z][0-9A-Za-z._+-]{0,31}$`；内容非空且 UTF-8 ≤ 256KB；文件名仅 `[A-Za-z0-9_.-]{1,64}`（防路径穿越）；分类 `[A-Za-z0-9_-]{1,32}`
- 公开市场只列出/下载 `approved`；`pending/rejected` 一律不可见（下载返回 403 `not_approved`）
- 新版本会把 listing 置回 `pending`、清空拒绝原因，旧版本保留在 `listing_versions`

## 灰度（canary）与回滚（2026-12-23 新增）

- **灰度候选**：`POST /listings/{id}/canary {version, content, filename?, percent=10, changelog?}` 设置候选版本（`canary_status=pending`，此时**不下发**）；`POST /listings/{id}/canary/review {action: approve|reject, reason?}` 审核（仅 pending 可审）；审核 `approved` 且 `percent>0` 时，公开下载按 **actor 稳定分桶**分流：`bucket = int(sha256(f"{listing_id}:{actor}")[:8],16) % 100 < percent` → 下发灰度版本，否则稳定版本；**无 actor（匿名）永不下发灰度**，同 actor 多次下载命中同一版本。
- **灰度比例**：`POST /listings/{id}/canary/percent {percent}`（0..100，0=暂停灰度）；**提升**：`POST /listings/{id}/canary/promote`（要求 canary 已 approved，写入 `listing_versions` 并置为稳定版本，清空 canary）；**放弃**：`POST /listings/{id}/canary/abort`。
- **回滚**：`POST /listings/{id}/rollback {version?}` → 默认回到上一个历史版本（`no_previous_version` 409），也可指定版本（不在历史里 400 `bad_version`）；置为 `approved`、`reviewed_by=rollback`、清空 canary；版本历史保留。
- **下载响应头**：`X-Listing-Version`（实际下发版本）、`X-Script-Sha256`、`X-Listing-Channel: stable|canary`、`Content-Disposition`。
- **不泄露**：公开 `GET /market/listings*` / 管理列表（不含 content）都不返回 `canary_*` 字段与内容；仅管理详情 `GET /listings/{id}` 含 canary 字段。
- 旧库自动迁移：`PRAGMA table_info(listings)` 检查并 `ALTER TABLE ADD COLUMN` 补 `canary_*` 8 列。
- CLI：`market canary <id> --file f --version 1.1.0 --percent 10 [--changelog]`、`market canary-review <id> --review-action approve|reject`、`market canary-percent <id> --percent 50`、`market canary-promote <id>`、`market canary-abort <id>`、`market rollback <id> [--version 1.0.0]`；`market download --actor <id> --out f` 输出含 `channel`。

## HTTP API

管理端（`X-Market-Admin-Token`，未配置 `PHONECTL_MARKET_ADMIN_TOKEN` 时 503 fail-closed，错误 token 401）：

| 方法/路径 | 说明 |
|---|---|
| `POST /listings` | 上传 `{name, content, version?, description?, category?, filename?, price_cents?, author?}` → 创建 pending |
| `GET /listings?status=&q=&category=&limit=&offset=` | 管理端列表（不含 content）+ `stats` |
| `GET /listings/{id}?include_versions=true` | 管理端详情（含 content + versions + canary 字段） |
| `POST /listings/{id}/versions` | `{version, content, filename?, changelog?}` → 新版本并回到 pending |
| `POST /listings/{id}/review` | `{action: approve|reject, reason?, reviewer?}` |
| `DELETE /listings/{id}` | 删除 listing 及版本 |
| `POST /listings/{id}/canary` | 设置灰度候选 `{version, content, filename?, percent?, changelog?}` |
| `POST /listings/{id}/canary/review` | `{action: approve|reject, reason?}` |
| `POST /listings/{id}/canary/percent` | `{percent}` 0..100 |
| `POST /listings/{id}/canary/promote` | 已 approve 候选提升为稳定版本 |
| `POST /listings/{id}/canary/abort` | 清除灰度候选 |
| `POST /listings/{id}/rollback` | `{version?}` 回滚（默认上一历史版本） |

公开市场：

| 方法/路径 | 说明 |
|---|---|
| `GET /market/listings?q=&category=&limit=&offset=` | 仅 approved |
| `GET /market/listings/{id}` | 仅 approved；不含 content/canary，含 versions 摘要 |
| `GET /market/listings/{id}/download?actor=` | 返回脚本文本，响应头 `X-Script-Sha256`、`X-Listing-Version`、`X-Listing-Channel`、`Content-Disposition`；灰度按 actor 分桶；下载次数 +1 并记录 actor |

`GET /health` → `{ok, admin_ready, db, version}`。配置了 `PHONECTL_AUDIT_DB` 时写操作自动记审计（`service=market`，不记内容/token）。

## CLI（本地 SQLite）

```bash
python -m phonectl market upload --file examples/scripts/hello.js --name "Hello 示例" --version 1.0.0 --author me
python -m phonectl market list --status pending
python -m phonectl market review <id> --review-action approve --reviewer me
python -m phonectl market download <id> --out hello.js
python -m phonectl market version <id> --file examples/scripts/hello.js --version 1.1.0 --changelog "fix"
python -m phonectl market show <id>
python -m phonectl market stats
# 灰度与回滚
python -m phonectl market canary <id> --file v2.js --version 1.1.0 --percent 10 --changelog "gray"
python -m phonectl market canary-review <id> --review-action approve
python -m phonectl market canary-percent <id> --percent 50
python -m phonectl market canary-promote <id>
python -m phonectl market rollback <id> --version 1.0.0
```

`--db` 默认 `data_root/market.db`（与服务端 `PHONECTL_MARKET_DB` 指向同一文件即可共享）。

## 测试

`tests/test_market.py` 6 passed：存储全生命周期（上传/拒绝/新版本/重复版本/审核/下载计数/搜索/统计/删除/校验错误）、HTTP 管理鉴权与公开市场可见性、下载响应头、未配置管理 token 503、CLI upload/review/download/list/stats；灰度/回滚 HTTP+CLI（分桶稳定性、百分比 0/100、匿名不下发、promote 需 approve、abort、默认/指定版本回滚、单版本 409、公开详情不泄露 canary）、旧库迁移补 canary 列。

## 限制（如实）

- 无用户账号/支付结算（`price_cents` 仅记录价格）；无评论/评分/举报；无签名校验（仅 sha256 完整性展示）
- 上传内容为纯文本脚本（UTF-8 ≤256KB），不支持二进制/多文件包
- 灰度是**按 actor 稳定分桶**的静态百分比，不支持按版本/地区/时间窗或自动指标回滚（需人工 promote/rollback）；无 Web 浏览/管理页面（仅 HTTP + CLI）
- 公开下载不鉴权（最小闭环按开放市场设计）；如需租户鉴权/防盗链需自行加网关
