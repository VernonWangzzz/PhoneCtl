# 主控-分控桥（分控设备池注册/心跳/聚合）

多主机部署：分控节点是另一台跑着 `phonectl serve` 的机器，向主控注册自己并周期心跳上报本机设备池；
主控用 `GET /subcontrols` 看节点在线状态、`GET /subcontrols/devices` 看本地 + 各分控的聚合设备池。

## 分控侧（`phonectl subcontrol run`）

```bash
# 首次：用主控 master token 注册，state 文件保存 id/secret（默认 <data_root>/subcontrol-client.json，chmod 600）
phonectl subcontrol run \
  --master-url http://10.0.0.5:8840 --master-token <MASTER_TOKEN> --name node-A \
  --url http://127.0.0.1:8840 --local-token "$PHONECTL_TOKEN" --interval 15

# 只上报一次（脚本/验收）
phonectl subcontrol run --master-url http://10.0.0.5:8840 --name node-A \
  --url http://127.0.0.1:8840 --local-token "$PHONECTL_TOKEN" --once --json
```

- 每次心跳：`GET <本机>/devices` 取本机设备池（裁剪为 `id/platform/name/state/meta`）→ `POST <主控>/subcontrols/{id}/heartbeat`，只带 `X-Subcontrol-Secret`（不再需要 master token）。
- state 文件丢了可用 `--master-token` 重新注册（沿用旧 id 的话会轮换 secret，旧 secret 立即失效）；心跳收到 401 且带了 `--master-token` 会自动重注册并重发。
- 环境变量：`PHONECTL_SUBCONTROL_MASTER_URL` / `PHONECTL_SUBCONTROL_MASTER_TOKEN` / `PHONECTL_SUBCONTROL_LOCAL_URL`（`--local-token` 默认取 `PHONECTL_TOKEN`）。
- 返回码：`0` 成功；`1` HTTP/网络错误；`2` 参数错误。

## 主控侧 HTTP API

| 方法 | 路径 | 鉴权 | 说明 |
|---|---|---|---|
| POST | `/subcontrols` | Bearer master token（租户 key 403 `master_only`） | 注册：`{name, url, token?, devices?, subcontrol_id?}` → 返回 `{id, secret, ...}`（secret 仅此响应返回一次，库中只存 sha256；同 id 重注册=更新+轮换 secret） |
| POST | `/subcontrols/{id}/heartbeat` | 仅 `X-Subcontrol-Secret` 头（无 Bearer） | `{devices?: [...]}`（省略则保留旧设备池）→ 更新 `last_seen`；错 secret 401、未知 id 404、非法设备 400 |
| GET | `/subcontrols` | master token | 列表 + 在线状态：`online`（`now-last_seen <= PHONECTL_SUBCONTROL_OFFLINE_AFTER`，默认 45s）、`status=online/offline/pending`、`device_count` |
| GET | `/subcontrols/devices` | master token | 聚合设备池：本地设备 `source=local/control_id=local`，分控设备带 `source=subcontrol/control_id/control_name/control_url/control_online` |
| DELETE | `/subcontrols/{id}` | master token | 移除分控登记 |
| POST | `/subcontrols/{id}/actions` | master token | 批量动作 fanout：`{device_ids[1..64], action, params?, jitter_ms?≤10000, max_workers?≤16, timeout_s?}`；白名单同单设备；逐设备返回 `results`（`ok/status/result` 或 `error`，screenshot 返回 `image_b64+content_type`）；`ok=全部成功` |
| POST | `/subcontrols/{id}/flows` | master token | 流程下发：`{name?, flow}` 经 `parse_flow` 校验后转发分控 `/flows/save`（用分控 token） |
| POST | `/subcontrols/{id}/flows/{flow_name}/run` | master token | 分控批量运行流程：`{device_ids[1..64], vars?, jitter_ms?, max_workers?, timeout_s?}` 转发分控 `/groups/_subcontrol/run` |

配置：`PHONECTL_SUBCONTROL_DB`（默认 `<data_root>/subcontrols.db`）、`PHONECTL_SUBCONTROL_OFFLINE_AFTER`（默认 45 秒）。

## 主控→分控动作转发

`POST /subcontrols/{id}/devices/{device_id}/action`（Bearer master token；租户 key 403 `master_only`）把白名单设备动作转发到分控控制面：

```bash
phonectl subcontrol call --master-url http://10.0.0.5:8840 --master-token <TOKEN> \
  --id <SID> --device <DEV> --action observe [--params '{"x":0.5,"y":0.5}'] [--json]
```

- 白名单动作（`phonectl.subcontrols.ACTION_ROUTES`）：`observe`（GET）、`screenshot`（GET，二进制按上游 Content-Type 透传）、`tap`、`tap_text`（`/tap-text`）、`swipe`、`type`（POST body=params）、`repair`（`rebuild` 从 params 变成 query 参数）；未知动作 400。
- 鉴权：主控用注册时保存的分控 `token` 作为 `X-PhoneCtl-Token` 调分控；分控侧 400/401/403/404/409/422 原样透传，5xx → 502 `subcontrol_http_<status>`，网络不可达 → 502 `subcontrol_unreachable`。
- 响应（非 screenshot）：`{ok, subcontrol_id, device_id, action, result}`；**不转发任意路径/脚本/流程**。

实测：`tests/test_subcontrols.py` 5 passed（新增：observe/tap/repair query/screenshot 二进制、未知动作 400、未知分控 404、上游 404 透传、上游 500→502、不可达→502、租户 403、CLI call 成功/404 rc1/坏 params rc2）；双真实 `phonectl serve` 实测 `subcontrol call --action observe --json` 经主控转发到分控真实 Android `R5CX00FAKE01`，返回 155 字 screen_text / 56 节点，未知设备 404 透传 rc1。

- 批量 fanout 与流程下发/运行（2026-12-23 新增）：`POST /subcontrols/{id}/actions` 并发转发白名单动作（jitter + max_workers，逐设备结果，单台 404/5xx 不拖累其他，`ok=success==total`）；`POST /subcontrols/{id}/flows` 下发流程（分控需为 master token 可写 `/flows/save`；SQLite 分控落本地，Postgres 分控落共享 `config_files`）；`POST /subcontrols/{id}/flows/{name}/run` 在分控按 device_ids 批量跑流程。`tests/test_subcontrols.py` 6 passed（含批量部分失败 404 结果、screenshot base64、流程校验/转发/运行、不可达 502、租户 403）。
- 限制：分控 `token` 在 `subcontrols.db` 中为明文（动作转发需要），库文件权限需自行保护；不支持任意脚本下发（仅 flow→`/flows/save` 白名单路径）、不支持分控间 fanout/跨分控聚合运行、批量任务无取消/进度轮询（同步等待整批返回）、批量上限 64 设备/16 并发；分控侧无反向回调主控，靠主控主动请求。

## CLI（批量/流程）

```bash
# 批量动作 fanout（返回 JSON；全部成功 rc=0，有失败 rc=1，参数错 rc=2）
phonectl subcontrol batch --master-url http://10.0.0.5:8840 --master-token <TOKEN> \
  --id <SID> --devices d1,d2 --action tap --params '{"x":0.5,"y":0.5}' --jitter-ms 0 --max-workers 4 --json
# 下发单个 flow JSON 文件（--name 可覆盖文件内 name）
phonectl subcontrol push-flow --master-url http://10.0.0.5:8840 --master-token <TOKEN> \
  --id <SID> --file flow.json --name demo --json
# 在分控按设备列表批量运行已下发 flow
phonectl subcontrol flow-run --master-url http://10.0.0.5:8840 --master-token <TOKEN> \
  --id <SID> --flow demo --devices d1,d2 --var k=v --jitter-ms 800 --max-workers 4 --json
```

实测：`tests/test_subcontrols.py` 7 passed（新增 CLI batch/push-flow/flow-run 转发参数与 rc：缺 --devices、坏 --params、缺文件、坏 --var → rc2）。

## 限制（如实）

- 已做注册/心跳/设备池聚合 + 白名单单设备动作转发 + 批量动作 fanout + flow 下发/批量运行；**任意脚本下发未做**（仅 flow JSON，走分控 `/flows/save`）。
- 设备 id 不去重：不同分控可能有同名设备 id，聚合用 `control_id` 区分。
- 心跳无 Bearer/mTLS/签名，仅 secret 头；HTTP 明文，公网请走 TLS 反代。
- 单机 SQLite 存储（`subcontrols.db`），多主控实例共享需共享卷或后续迁移。
