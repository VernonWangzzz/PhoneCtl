# 备份与恢复

## 数据目录（SQLite 默认）

- `phonectl backup [--out <zip>] [--data-dir <dir>] [--include-token] [--include-runs]`：SQLite backup API 一致性快照 + 配置 JSON
  （groups/flows/setup + tenants/ui_templates/templates 白名单），zip 内 `manifest.json`（sha256/size），默认不含 token 与 runs；文件 0600。
- `phonectl restore <zip> [--data-dir <dir>] [--force]`：校验 manifest 路径（拒绝绝对路径与 `..` 穿越）与 sha256 后恢复；目标冲突需 `--force`。
- 限制：SQLite 库为单文件快照；不包含运行中进程内存态；不备份本机 token（除非 `--include-token`）。

## PostgreSQL 后端

- `phonectl db backup --postgres <dsn> [--schema public] [--tables a,b] [--out <zip>]`：导出 schema 下 base table 为 zip：
  `manifest.json` + `tables/<name>.json`（列名 + 行值；bytes/datetime/Decimal 用标记对象），每表 sha256，文件 0600。
- `phonectl db restore --archive <zip> --postgres <dsn> [--schema <schema>] [--force]`：先全量校验 sha256、检查目标表/列存在；
  默认要求目标表全空（否则 `table_not_empty`）；`--force` 先 `TRUNCATE TABLE ... CASCADE` 再事务导入，并重置 identity/serial 序列。
- 包含集群 `config_files`（共享 flows/groups/profiles 配置表）等所有 base table 数据。
- 限制（如实）：仅数据导出，**不含 DDL/索引/视图/约束/触发器/函数**（目标 schema 需由各 store 先建表）；整表 JSON 载入内存，
  适合中等规模数据；无并发导出/压缩级别选项；大库建议使用 `pg_dump -Fc` 配合标准 PostgreSQL 工具。
- DSN 含密码时注意 shell history/环境变量泄露风险；错误信息不打印密码。
