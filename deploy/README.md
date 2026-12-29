# 部署产物（反向代理示例 + Helm chart）

| 路径 | 说明 | 验证状态 |
|---|---|---|
| `Caddyfile.example` | Caddy 自动 TLS 反代：控制面公网暴露 + 管理台内网（basic_auth）+ 默认屏蔽 `/metrics` | 仅示例配置；本机未启动 Caddy 实测 |
| `nginx.conf.example` | Nginx TLS 终止（控制面 HTTPS + SSE/WS 透传 + 管理台内网 allow 列表 + `/metrics` deny） | 仅示例配置；本机未启动 Nginx 实测 |
| `helm/phone-ctl/` | Helm 3 chart：7 个组件 Deployment/Service、Secret（token 注入）、PVC（共享 `/data`）、可选 Ingress(TLS) | 已用官方 helm v3.16.3 执行 `helm lint` + `helm template` 校验（**未部署到真实 K8s 集群**） |

## 内置 TLS（不经反代）

不准备反代时可直接给进程开 HTTPS（uvicorn SSL；环境变量 `PHONECTL_TLS_CERT` / `PHONECTL_TLS_KEY`，两者必须同时设置且文件存在，否则启动失败）：

```bash
openssl req -x509 -newkey rsa:2048 -nodes -keyout key.pem -out cert.pem -days 365 \
  -subj "/CN=phonectl.local" -addext "subjectAltName=DNS:phonectl.local,IP:127.0.0.1"
PHONECTL_TLS_CERT=$PWD/cert.pem PHONECTL_TLS_KEY=$PWD/key.pem phonectl serve
# 服务同理：PHONECTL_TLS_CERT=... PHONECTL_TLS_KEY=... python -m services.audit.app
```

- 支持控制面 `phonectl serve` 与 `cloud/billing/audit/licensing/market/vision` 服务；`phonectl mcp`（MCP 端口）未走该参数。
- 不做 HTTP→HTTPS 自动重定向；客户端/桌面启动器请用 `https://` URL（`PHONECTL_URL`）。

## Helm

```bash
helm lint deploy/helm/phone-ctl
helm template phonectl deploy/helm/phone-ctl > /tmp/rendered.yaml
helm install phonectl deploy/helm/phone-ctl \
  --set tokens.existingSecret=phone-ctl-tokens \
  --set ingress.enabled=true --set ingress.host=phonectl.example.com
```

- 生产务必用 `tokens.existingSecret` 预建 Secret（键名：`PHONECTL_TOKEN`/`PHONECTL_CLOUD_ADMIN_TOKEN`/`PHONECTL_BILLING_ADMIN_TOKEN`/`PHONECTL_BILLING_WEBHOOK_SECRET`/`PHONECTL_AUDIT_ADMIN_TOKEN`/`PHONECTL_LICENSE_ADMIN_TOKEN`/`PHONECTL_MARKET_ADMIN_TOKEN`/`PHONECTL_SCRIPT_KEY`/`DEEPSEEK_API_KEY`），不要用 values 里的占位明文。
- 存储：默认创建 1Gi RWO PVC 挂到各组件 `/data`；已有 PVC 用 `persistence.existingClaim`。
- 限制（如实）：镜像需自行 build & push（values 里是本地 tag `phone-ctl:0.1.0` / `phonectl-vision:0.3.0`）；单副本 RWO 卷不支持滚动多副本；未含 HPA/NetworkPolicy/ServiceMonitor。
