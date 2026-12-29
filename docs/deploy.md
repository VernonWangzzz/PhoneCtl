# 私有化部署（Docker Compose）

## 组成

`docker-compose.yml` 在同一个私有桥接网络 + 共享数据卷 `phone_ctl_data:/data` 中启动 7 个服务，均只映射到宿主机 `127.0.0.1`（默认不暴露公网）：

| 服务 | 镜像/构建 | 端口 | 说明 |
|---|---|---|---|
| `vision` | `services/vision/Dockerfile` → `phonectl-vision:0.3.0` | 8850 | 视觉服务（OCR RapidOCR + YOLOX；模型构建期下载校验） |
| `control` | 根 `Dockerfile` → `phone-ctl:0.1.0` | 8840/8841 | 控制面 REST/SSE/WS/MCP（`python -m phonectl serve`） |
| `cloud` | 同上 | 8853 | 多租户/API Key/配额；Web 管理台 `/admin` |
| `billing` | 同上 | 8854 | 套餐/卡密/订单/账本/支付回调 |
| `audit` | 同上 | 8855 | 跨服务审计日志（append-only SQLite） |
| `licensing` | 同上 | 8852 | 离线 License 校验 + 在线激活/心跳 |
| `market` | 同上 | 8856 | 脚本市场（上传/审核/下载/版本，`/market/listings*`，管理台 `/` 无页面） |

- 全部 SQLite 文件固定在共享卷 `/data`：`tenants.db`（cloud + control + billing 共用）、`billing.db`、`audit.db`、`licensing.db`、`market.db`
- `vision` 默认 `PHONECTL_VISION_WARMUP=1`（Dockerfile ENV + compose environment 同值）：容器启动即加载 RapidOCR 模型，避免首个 `/ocr` 请求吃冷启动（2026-12-23 起默认；镜像需重建后生效）
- 控制面环境：`PHONECTL_HOST=0.0.0.0`、`PHONECTL_VISION_URL=http://vision:8850`、各库路径 `/data/*`、`DEEPSEEK_API_KEY/BASE_URL`（可选）
- 各服务均配置 Python urllib 健康检查 + `restart: unless-stopped`；`control` 依赖 `vision` 健康，`billing` 依赖 `cloud` 健康

## 使用

```bash
cp .env.example .env
# 编辑 .env：替换所有 change-me/replace-with 占位 token，生产用 openssl rand -hex 24
docker compose up -d --build
docker compose ps
curl http://127.0.0.1:8853/health
open http://127.0.0.1:8853/admin
docker compose down
```

- `.env.example` 只含占位值，`.env` 已加入 `.gitignore`；`docker-compose.yml` 中的 `${VAR:-change-me-...}` 仅作本地默认，生产必须覆盖
- 镜像构建：根 `Dockerfile`（python:3.13-slim + `pip install .`）；`.dockerignore` 排除 `.venv/.git/agents/dist/...`
- 修改 `PHONECTL_HOST`/`PHONECTL_HTTP_PORT`/`PHONECTL_MCP_PORT` 可改变控制面监听（默认仍 127.0.0.1:8840）

## Prometheus 指标（`/metrics`）

控制面与全部 6 个服务都暴露 Prometheus 文本格式（0.0.4）`GET /metrics`（公开只读，与 `/health` 同策略，生产由反代/网段隔离）：

| 服务 | 地址（本机） | `phonectl_info{service="..."}` |
|---|---|---|
| control | `127.0.0.1:8840/metrics` | `control` |
| vision | `127.0.0.1:8850/metrics` | `vision` |
| licensing | `127.0.0.1:8852/metrics` | `licensing` |
| cloud | `127.0.0.1:8853/metrics` | `cloud` |
| billing | `127.0.0.1:8854/metrics` | `billing` |
| audit | `127.0.0.1:8855/metrics` | `audit` |
| market | `127.0.0.1:8856/metrics` | `market` |

指标（`phonectl/metrics.py`，零额外依赖，进程内线程安全）：
- `phonectl_info{service,version}` / `phonectl_service_info{service,version}`（gauge，恒 1）
- `phonectl_uptime_seconds`（gauge，进程内 uptime）
- `phonectl_http_requests_total{method,path,status}`（counter；`path` 用路由模板如 `/devices/{device_id}/observe`，未匹配路由统一 `unmatched` 防高基数）
- `phonectl_http_request_duration_seconds_sum/_count{method,path}`（summary，无分位数）

Prometheus 抓取示例：

```yaml
scrape_configs:
  - job_name: phonectl
    metrics_path: /metrics
    scrape_interval: 15s
    static_configs:
      - targets:
          - "127.0.0.1:8840"  # control
          - "127.0.0.1:8850"  # vision
          - "127.0.0.1:8852"  # licensing
          - "127.0.0.1:8853"  # cloud
          - "127.0.0.1:8854"  # billing
          - "127.0.0.1:8855"  # audit
          - "127.0.0.1:8856"  # market
```

- 实测（2026-12-23）：`tests/test_metrics.py` 5 passed（渲染/标签转义/线程安全/路由模板与 `unmatched`/7 个服务均暴露 `/metrics`）；真起 `phonectl serve`（18840）`/metrics` 200 `text/plain; version=0.0.4; charset=utf-8`，含 `/health 200`、`/devices 401`、`/devices 200` 计数与 duration summary。
- 注意：`vision` 镜像需重建后才包含 `phonectl/metrics.py`（Dockerfile 已加 `COPY phonectl/__init__.py` / `metrics.py`）；指标为单进程内存计数（restart 清零、无多副本聚合）；未做 Helm chart / 内置 TLS 反代 / 指标告警规则。

## TLS / 反向代理 / Helm

- **内置 TLS**（不经反代）：控制面 `phonectl serve` 与 `cloud/billing/audit/licensing/market/vision` 服务支持 `PHONECTL_TLS_CERT` + `PHONECTL_TLS_KEY`（uvicorn SSL；两者必须同时设置且文件存在，否则启动报错退出）。实测：自签证书起 `phonectl serve`（18443）→ `https://127.0.0.1:18443/health` 200、`https://.../metrics` 200 含 control info、明文 HTTP 到同端口被拒（RemoteDisconnected）；只设 CERT 缺 KEY → 退出码 2 + `✘ TLS 配置不完整`。不做 HTTP→HTTPS 重定向；`phonectl mcp`（MCP 端口）未走该参数。
- **反向代理示例**（`deploy/`）：`deploy/Caddyfile.example`（自动 TLS + 管理台 basic_auth + `/metrics` 403）、`deploy/nginx.conf.example`（TLS 终止 + SSE/WS `Upgrade`/`proxy_buffering off` + 管理台内网 allow + `/metrics` deny）；仅示例配置，本机未启动 Caddy/Nginx 实测。
- **Helm chart**（`deploy/helm/phone-ctl/`）：7 组件 Deployment/Service、Secret（tokens 注入或 `tokens.existingSecret`）、PVC（共享 `/data` 或 `persistence.existingClaim`）、可选 Ingress（`ingress.tls.enabled` 时强制要求 `tls.secretName`）。已用官方 helm **v3.16.3**（SHA-256 校验下载）执行 `helm lint` + `helm template`：`1 chart(s) linted, 0 failed`；默认渲染 `Deployment×7 + Service×7 + Secret×1 + PVC×1`（control 挂 `/data`、vision 不挂卷、`PHONECTL_VISION_URL=http://phonectl-phone-ctl-vision:8850`）；`ingress.enabled/tls + existingSecret + existingClaim` 变体渲染 Ingress TLS 且无 Secret/PVC。**未部署到真实 K8s 集群**；镜像需自行 build & push；单副本 RWO 卷无滚动多副本；无 HPA/NetworkPolicy/ServiceMonitor。
- `tests/test_tls_and_helm.py` 5 passed（TLS 参数分支、所有入口都接线 tls、反代示例关键配置、chart 静态结构、有 helm 时 lint/template/渲染断言/缺 tls.secretName 报错）。

## Redis 协调（多 worker 基础件）

`phonectl/coord.py`（零第三方依赖极简 RESP2 客户端 + `LeaderLock`）与 `phonectl/scheduler/leader.py`（`SchedulerSupervisor`）：

- **调度器 leader 选举**：设置 `PHONECTL_REDIS_URL=redis://[:password@]host:port[/db]` 后，`phonectl schedule-start` 多实例只让 leader 启动 APScheduler；follower 每秒尝试竞选，leader 每 tick 续租（Lua 校验持有者 `PEXPIRE`），租约丢失/Redis 抖动时自动停止调度器并降级待命；退出时按持有者校验释放锁。`PHONECTL_SCHEDULER_LEADER_TTL_MS`（默认 15000）控制租约时长。
- **队列跨进程原子领取**：`TaskQueue.claim_next()` 改为 `BEGIN IMMEDIATE` 事务包裹「选任务 + 置 running」，同一 SQLite 文件多进程/多连接并发领取不会重复。
- **实测（2026-12-23，本机 Docker `redis:7-alpine` 端口 6399）**：`RedisClient` PING / `LeaderLock` acquire 互斥 / renew / 非持有者 release 拒绝 / 持有者 release 后 key=None；两个真实 `phonectl schedule-start` 进程（TTL 3000ms）→ 只有 n2 输出 `✔ 已获得 leader，调度器启动`，n1 输出 `… follower 待命（另一实例为 leader）`；n2 SIGINT 优雅退出后 2s 内 Redis holder 变为 n1 且 n1 输出 `✔ 已获得 leader`；全部退出后 `phonectl:scheduler:leader` 为 None。
- `tests/test_coord.py` 8 passed（进程内假 RESP 服务器覆盖客户端/锁/过期接管；`SchedulerSupervisor` 状态机 fake lock/svc；双 supervisor 经假 Redis failover；坏 URL 时 `schedule-start` 返回 2；4 连接并发领取 30 个队列任务无重复）。
- 限制（如实）：**控制面仍未无状态化**（`AppState` 设备/Agent 会话/SSE 在内存，多副本仍需 sticky 路由/共享会话，未做）；各 SQLite store（cloud/billing/licensing/market/audit）**未迁移 Postgres**；`RedisClient` 无 TLS/sentinel/cluster/连接池/自动重试，仅用于秒级协调；配额并发租约本来就已走共享 SQLite `leases` 表（多进程可用），不依赖 Redis。

## 限制（如实）

- `control` 容器未纳入本机 8840 实测（宿主机已有 `phonectl serve` 占用），仅用 `docker run` 在 8870 验证镜像健康与鉴权
- `vision` compose 服务未重新拉起测试（宿主机 8850 已被本机视觉服务占用）；`phonectl-vision:0.3.0` 镜像来自此前 M20 构建/实测记录
- 容器内控制面无 USB/本机 WDA 访问（无 `/dev/bus/usb`、无宿主机 ADB/WDA 转发）；本部署适合 Agent 出站 WSS 设备与云控多租户服务；需要 USB 真机时在本机运行 `phonectl serve` 或额外配置设备挂载/adb 远程/WDA 转发
- SQLite 单机共享卷，不支持多副本水平扩展；备份请停写后复制 `/data` 卷
- 未提供 TLS/反向代理/域名证书（建议前置 Nginx/Caddy 且勿直接公网暴露管理端口）

## 集群栈与验收

- 参考栈：`docker compose -f docker-compose.cluster.yml up --build -d`（需要自行设置 `PHONECTL_TOKEN`、`PHONECTL_POSTGRES_PASSWORD`；服务：postgres/redis/control-a/control-b/gateway，控制面 8840/8841，网关 8860）。
- 验收脚本：`PHONECTL_TEST_POSTGRES_DSN=postgresql://... PHONECTL_TEST_REDIS_URL=redis://... python tools/cluster-smoke.py --json`（两副本 + 网关端到端；脚本会清理 `phonectl:gw:route:*` 残留键）。
- 备份/恢复/迁移：`phonectl db backup|restore`（PostgreSQL 逻辑 zip，仅数据）、`phonectl upgrade --migrate --postgres <dsn>`（先 PG 备份再各 store 建表/补列）；SQLite 路径保持原 `phonectl backup/restore`、`upgrade --migrate`。
- 指标：`/metrics` 增加 `phonectl_cluster_{enabled,replicas,agents_online,device_owners}`。
