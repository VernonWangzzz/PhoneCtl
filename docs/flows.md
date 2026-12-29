# 流程语法（Flow）

流程文件是 JSON：顶层 key 为流程名，`_说明` 等以下划线开头的 key 会被忽略。兼容旧版流程文件的写法（`{"op": "tap 设置", "note": "..."}` 或纯字符串 `"tap 设置"`）。

```json
{
  "ios-settings": {
    "description": "只读巡检",
    "variables": { "bundle": "com.apple.Preferences" },
    "steps": [
      "launch {{bundle}}",
      {"op": "tap 无线局域网", "note": "进入 WLAN 页"},
      "wait 飞行模式 8",
      "observe",
      {"op": "click_text 设置", "on_error": "continue"},
      {"op": "tapc 无线局域网", "retry": {"times": 2, "interval": 0.5}}
    ]
  }
}
```

## 步骤字段

| 字段 | 默认 | 说明 |
|---|---|---|
| `op` | 必填 | 命令行形式 `"tap Menu"`，或 dict 写法配合其他字段 |
| `note` | `""` | 步骤标签（证据表里显示） |
| `retry` | 无 | `{"times": 0..5, "interval": 秒}` |
| `on_error` | `"fail"` | `fail` 中止；`continue` 记失败继续 |
| `timeout` | 无 | `wait` 的超时秒数（也可直接把秒数写在字符串尾部：`"wait 飞行模式 8"`） |

## 支持的操作

| op | 用法 | 行为 |
|---|---|---|
| `launch` | `launch <bundle>` | 启动 App 并校验前台 |
| `tap` / `tapc` / `tapn` / `click_text` | `tap <label>` | 走感知降级链（tree → ocr → template）定位后点按；定位失败**不点** |
| `click_image` | `click_image btn.png` | 强制用模板找图（`templates/` 目录） |
| `tapxy` | `tapxy 22 84` | 按 iPhone point 坐标点按（越界直接失败）；定位失败时的 escape hatch |
| `type` | `type hello` / `type hello @field` | `@field` 先找 TextField 点中再输入 |
| `wait` | `wait 飞行模式 8` | 轮询屏幕文本，超时（默认 6s）即失败 |
| `expect` | `expect 接入无线局域网` | 立即断言屏幕文本包含该文案 |
| `observe` | `observe [期望子串]` | 落截图 + 节点，可带断言 |
| `swipe` | `swipe up\|down\|left\|right` | 手势 |
| `back` | `back` | 返回上一级 |
| `logbox` / `dismisslogbox` | — | 检测到 LogBox 警告条才点掉 ⊗，否则跳过（绝不盲点） |
| `sleep` | `sleep 2` | 等待 |
| `log` | `log 文本` | 打印 |

## 变量

`{{bundle}}` 等变量必须先在 `variables` 里声明，或通过 `--var k=v` 传入；否则校验失败（避免跑起来才 KeyError）。

## 证据

每次 run 落在 `~/Library/Application Support/phone-ctl/runs/<run_id>/`（可用 `PHONECTL_DATA` 覆盖）：

```
run.json      # meta + 每个步骤（op / verdict / 定位来源/置信度/bbox / 证据）
report.md     # 人看的步骤表 + 失败步骤
shots/        # 截图（observe 与失败步骤必存）
```

```bash
phonectl run --flow ios-settings          # 跑默认 profiles/flows.json
phonectl run --flow ios-settings --var bundle=com.apple.Preferences
phonectl diff <run_a> <run_b>              # 两次 run 的步骤覆盖/结果差异
phonectl fanout --flow ios-settings --devices d1 d2
```

## AI 生成流程

```bash
export PHONECTL_LLM_BASE_URL=https://api.deepseek.com/v1
export PHONECTL_LLM_API_KEY=...
export PHONECTL_LLM_MODEL=deepseek-chat
phonectl flow-gen "打开菜单，等门店出现，截个图" --name menu-check
phonectl flow-gen "打开菜单，等门店出现" --refine "最后加一步返回" --save
```

模型输出必须通过 schema 校验（未知 op / 未声明变量都会被拒并回喂错误重试一次）；`--save` 前只打印不落盘。

## 录制/流程 → 主机侧 JS（`phonectl flow-js`）

录制结果与流程文件都是 JSON steps，可直接导出为 `phonectl host-js` 可运行的 ES5 脚本（无需 Agent/Rhino）：

```bash
phonectl flow-js --flow ios-settings                        # 打印 JS（默认 profiles/flows.json）
phonectl flow-js --flow ios-settings --out /tmp/settings.js   # 写文件
phonectl host-js --device <id> --file /tmp/settings.js --params '{"bundle":"com.apple.Preferences"}'
```

映射与差异（如实）：
- `tap/tapc/tapn/click_text` → 先 `clickText`（无障碍树），未命中再用 `ocr()` 文本块中心点击兜底（需 macOS Vision）；不含 template/VLM 与证据截图。
- `wait`/`expect`/`observe [text]` → `waitText`/`screenText` + OCR 文本兜底，失败抛错；`observe` 只打印 `screenText()` 前 80 字。
- `tapxy x y` → `screenSize()` 得宽高后归一化 `tap(x/w, y/h)`，保留越界检查。
- `type text [@field]`、`swipe up/down/left/right`（要求字面量方向）、`back`、`logbox/dismisslogbox`、`log/sleep/launch` 均映射；`{{var}}` → 运行时 `params` 覆盖（值转字符串）；`retry`/`on_error: continue` → `_retry`/try-catch。
- **`click_image`（模板找图）主机 JS 无 API → 生成期报错返回 2**，不产出半截脚本。
- `tests/test_flow_jsgen.py` 5 passed（映射/变量/重试/生成期报错 + 真 Node 端到端驱动 FakeDriver 坐标断言 + CLI 打印/写文件/JSON/错误码）；真机 Android adb `R5CX00FAKE01` 用生成脚本 `observe + log` 实测 `ok=true rpcs=2`，日志含真实屏幕文本；`tests/test_js_host.py` 加 log+rpc 同块到达死等回归（HostJsRunner 改原始字节缓冲按行切分）。

## JS 兼容别名与主机侧 API

- `flow-js` 生成的脚本与手写脚本可使用别名：`logd/logi/logw/loge/oge`、`toast`、`back()`、`home()`、`launchApp(pkg)`、`getPackageName()`、`setText/inputText`（映射见 `runtime/js/compat_aliases.js`；Android Rhino prelude 同名支持）。
- `phonectl host-js` 新增：`currentPackage()`、`findColor(color, tol, roi)`、`findMultiColor(colors, tol, roi)`、`findImage(templateB64, threshold, roi)`、`clickColor(...)`；返回值/ROI 语义与 Android 端同名 API 对齐（找不到返回 null；ROI `[x,y,w,h]`；纯色模板拒绝）。
- 限制（如实）：主机侧无悬浮窗/HTML、设备文件操作、剪贴板/相册（驱动未实现时 `not_supported`）；`ocr()` 默认 2s 超时（`PHONECTL_HOST_JS_OCR_TIMEOUT`），macOS Vision 不可用时返回 `ocr_timeout`，脚本可用 `try/catch` 兜底。

## 多副本共享 flows

- `PHONECTL_DB_BACKEND=postgres` 时 flows 存共享 `config_files` 表：`/flows`、`/flows/{name}`、`/flows/save`、`/flows/{name}/run`、
  `/groups/{name}/run` 与 `/record/stop` 均读写共享数据，任意副本保存/运行/读取一致；租户按 `tenant:<tid>` 隔离；master 默认 key `master`，
  自定义 `flows` 路径按 `path:<绝对路径>` 分 key（各副本路径字符串需一致）。
- SQLite 单机仍用本地 `profiles/flows.json` / `tenants/<tid>/flows.json`（原行为不变）。
- 集群模式定时任务（schedules）创建时 `flows` 记录为 `cfg:<config_store_key>`，调度器触发 `fire_schedule` 从 ConfigStore 读共享 flows 运行（仍支持本地模式路径）。
- 集群模式 `/ui-templates*`（H5 JSON 模板）也存 `config_files(namespace="ui_templates")`，跨副本共享；SQLite 单机仍本地 `ui_templates/`。
- 限制：最后写入生效（无冲突合并/版本号）；模板图片等非 JSON 资源不在共享范围；调度器每次触发新建 DB 连接读取 flows。
