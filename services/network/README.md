# services/network — IP 代理池（M22）

`proxy_pool.py`：HTTP/SOCKS5 代理池，按设备粘性分配出口、健康检查、失败冷却与自动切换。

## 配置

```bash
export PHONECTL_PROXIES='http://user:pass@1.2.3.4:8080,socks5://5.6.7.8:1080'
export PHONECTL_PROXY_CHECK_URL='http://httpbin.org/ip'   # 可选，默认 httpbin /ip（JSON origin/ip）
phonectl proxy list                                         # 状态表
phonectl proxy check                                        # 经每个代理实测出口 IP / 延迟
phonectl proxy select --device android-a1b2c3d4e5f60718     # 按设备粘性选代理
```

环境变量/代理 URL 含凭据，**不要写入仓库或日志**。

## Python 用法

```python
from services.network.proxy_pool import ProxyPool, ProxyPoolError

pool = ProxyPool.from_env(timeout=5, max_failures=2, cooldown_s=60)
r = pool.health_check("http://user:pass@1.2.3.4:8080")   # {ok, latency_ms, exit_ip, error}
url = pool.select("device-1")                              # 粘性；全挂 fail-closed 抛 ProxyPoolError
import httpx
with httpx.Client(**pool.httpx_kwargs("device-1")) as client:
    resp = client.get("https://example.com/")
    if resp.status_code >= 400:
        pool.report_failure(url, device_id="device-1", error="http_5xx")
    else:
        pool.report_success(url, latency_ms=123.4)
```

## 行为

- 协议白名单：`http/https/socks5/socks5h/socks4`；其他协议构造时报错；空配置报错。
- `select(device_id)`：设备已有健康绑定直接复用；否则健康代理中选延迟最低（无延迟数据则轮询）；失败解除绑定并记录 `last_switch`。
- `report_failure(url, device_id)`：累计失败，达到 `max_failures` 标记不健康并进入 `cooldown_s` 冷却；冷却到期后重新可用。
- `health_check(url, http_get=...)`：可注入 HTTP 调用便于单测；默认用 `httpx.Client(proxy=url)` 实际请求检查 URL；失败记录 `error/unhealthy_until`。
- 全不健康时默认 fail-closed（`allow_unhealthy=True` 才兜底返回）。

## 验证（2026-12-22）

- `tests/test_proxy_pool.py` 3 passed：
  - 解析/去重/协议校验/空配置报错；粘性、两次失败切走并记录 `last_switch`、全挂 fail-closed、`allow_unhealthy` 兜底
  - 注入 `http_get` 健康检查（exit_ip 取 origin 首段、超时失败）；**真实 httpx 经本地线程 HTTP 代理**请求 `http://check.local/ip` → `192.0.2.55`，`httpx_kwargs` 返回本地代理
  - CLI `proxy list/select` 子进程；空 `PHONECTL_PROXIES` 返回非 0 且提示未配置
- 尚未做：合作伙伴 API 动态拉取/续期代理、按设备池分片、控制面 Web 管理/代理绑定到具体 App 请求；真实公网代理未实测（需用户提供授权代理）。

## 合规提示

仅使用你获得授权的代理出口；遵守目标应用/网站的服务条款、robots 与当地法律法规；不得用于绕过访问控制、欺诈、撞库或侵犯他人权益。phone-ctl 不提供、不托管任何代理资源。
