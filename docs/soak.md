# Soak 稳定性压测

`tools/soak.py`：内置虚拟驱动 `SoakDriver`（多台虚拟设备，零真机依赖），并发反复执行流程，统计失败率、延迟、RSS、线程增量，输出 `report.json` / `report.md`，按阈值给出退出码（0 通过 / 1 未达标）。

## 用法

```bash
# 固定总次数：20 台虚拟设备、8 并发、共执行 40 次
.venv/bin/python tools/soak.py --devices 20 --workers 8 --iterations 40 --out /tmp/soak-20

# 按时长：4 台设备、4 并发、跑 10 秒
.venv/bin/python tools/soak.py --devices 4 --workers 4 --iterations 0 --duration 10 --out /tmp/soak-10s

# 自定义流程 / 慢速设备模拟
.venv/bin/python tools/soak.py --devices 8 --workers 4 --iterations 20 --step-ms 50 \
  --flow-file my-flows.json --out /tmp/soak-custom
```

参数：`--devices 1..200`、`--workers 1..100`、`--iterations`（0 则按 duration）、`--duration` 秒、`--step-ms` 每步虚拟延迟、`--flow-file`（顶层 `{流程名: {...}}`，默认 `DEFAULT_FLOW`）、`--out` 报告目录、阈值 `--max-fail-rate`（默认 0）、`--max-rss-growth-mb`（默认 64）、`--max-threads-extra`（默认 8）。

## 压测内容

- 每轮对动态设备（`soak-000` …）执行同一流程：`launch com.demo.app → tap Menu → wait Pickup 8 → type Latte → swipe up → observe`
- 通过真实控制面组件：`Config`、`AppState` + `DevicePool`（`acquire_sync/release_sync` 独占租约）、`FlowEngine` + `PerceiveChain([TreePerceiver()])`、证据 run 目录（每轮结束清理，控制磁盘）
- 统计：total / ok / failed / fail_rate、p50/p95/max 延迟、吞吐、RSS（初始/峰值/最终/增长）、线程（初始/峰值/最终/增长）
- 判定：失败率、RSS 增长、线程净增（结束时 active_count − 初始）任一超阈值 → `violations` 非空、`ok=false`、退出码 1

## 限制（如实）

- 内置驱动为虚拟设备（`screenshot` 返回缓存 PNG、点击/输入为计数/延时），**不代表真机性能**；真实 72h 多机 soak 需在真机环境用 `phonectl run/fanout` 外加循环与本工具思路扩展（当前未做）
- 每步延迟包含 FlowEngine 自身稳定等待（约 1s/流程），因此吞吐/延迟反映控制面流程开销而非设备极限
- 仅压流程执行链路，未覆盖 WDA/ADB 长连接重连、设备墙 FramePump 长期推流、SQLite 租约长期清理等场景
- 未做 72h 长跑；建议先跑 30–60 分钟观察 RSS/线程/磁盘趋势

## 真机模式

真机只读巡检请用 `tools/soak-real.py`：它通过控制面 HTTP 对真实设备循环 screenshot/observe/stream，与本工具的虚拟多设备流程压测互补。
