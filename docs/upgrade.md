# 升级检查与数据迁移

## 版本检查

- `phonectl upgrade --check --manifest <path|url>`：离线 release manifest 对比当前版本，只读、不下载不替换 `.app`；自动安装仍需手工下载/替换（如实：未实现自更新安装器）。

## 数据目录迁移（SQLite，默认）

- `phonectl upgrade --migrate [--data-dir <dir>] [--services-dir <dir>] [--dry-run] [--no-backup]`
  - 扫描数据目录（及 services 缓存目录）中的 SQLite 库（`schedules.db` / `market.db` / `licensing.db` 等登记库），
    默认先 `create_backup` 生成一致性快照，再应用幂等结构迁移（记录在 `_schema_migrations`），检查 `integrity_check`；
  - 其余库（tenants/billing/audit 等）由服务启动时自动建表；迁移失败/备份失败返回非 0 且不继续。

## PostgreSQL 后端迁移

- `phonectl upgrade --migrate --postgres <dsn>`（或 `PHONECTL_DB_BACKEND=postgres` + `PHONECTL_POSTGRES_DSN`）：
  - 先做 PG 逻辑备份（默认 `~/.cache/phonectl/backups/pg-backup-<ts>.zip`，可用 `docs/backup.md` 的恢复命令回滚）；
  - 按连接 `current_schema()` 解析目标 schema；实例化 9 个 store（Schedule/SubControl/Audit/Market/License/Script/Tenant/Billing/TaskQueue）
    建表/补列（幂等）；
  - 输出 `tables_before/tables_after/missing_tables/errors/backup`，`--dry-run` 只读表列表；`--json` 供脚本消费。
- 限制：PG 路径只覆盖上述 store 的表/列迁移；二进制版本替换仍手工；无在线双写迁移，跨大版本建议停机窗口 + 备份 + 校验。
