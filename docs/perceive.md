# 感知链（tree → OCR → 模板 → VLM）

`phonectl/perceive/chain.py` 按 `Config.perceive` 顺序降级，命中且 `confidence ≥ min_confidence`（默认 0.55）即返回；`find --by <name>` 可强制单通道（没有该感知器报 `LocateError`）；定位失败**不盲点**（`tap_text`/`tap`/`click_text` 全部 fail-closed）。

- 单级异常不阻断降级链：`PerceiveChain.locate` 捕获每个感知器抛的异常并继续下一级（错误记录在 `below_threshold` 里，如 `ocr:error:RuntimeError`）。
- **macOS Vision 瞬态失败**（2026-12-23 实测）：系统高负载/内存紧张时 `VNRecognizeTextRequest` 的 `performRequests_error_` 会偶发返回 `e5rt_execution_stream_operation_create_precompiled_compute_operation_with_options call failed (13)`（Apple E5RT/ANE 资源错误）。`recognize()` 已内置最多 3 次重试（0.15s/0.35s 退避），仍失败才抛；`tests/test_ocr.py` 的 3 个 Vision 用例遇到该错误会 `skip`（reason 带 E5RT），不是回归。`tools/ocr-bench` 遇到该错误需重跑。

## 模板找图（template）

- 模板放 `templates/`（PNG，OpenCV `matchTemplate` `TM_CCOEFF_NORMED`，多尺度 0.8–1.25，阈值 0.6）。
- 制作：在稳定页面上截一张真机图，按行/图标裁切即可（分辨率需同当前设备缩放；换机重截）。
- 用法：把裁好的 PNG 放到 `templates/`（或用 `--by template` 指定路径），执行 `phonectl find <模板.png> --by template`；命中返回归一化 bbox 与中心坐标。

## VLM 兜底（vlm，默认关闭）

- 开启：`PHONECTL_VLM_ENABLED=1`（`Config.vlm_enabled`）；`build_chain` 在开启时若 `perceive` 列表没写 `vlm` 会自动追加为最后一级兜底；预算 `PHONECTL_VLM_MAX_CALLS`（默认 5）超限抛 `VlmBudgetExceeded`。
- 配置（可独立于对话 LLM）：`PHONECTL_VLM_BASE_URL` / `PHONECTL_VLM_API_KEY` / `PHONECTL_VLM_MODEL`；未配回落 `PHONECTL_LLM_*`；`PHONECTL_VLM_THINKING=disabled` 会带 `thinking:{"type":"disabled"}`（看图模型如 GLM-4.5V 需要关 thinking）；`PHONECTL_VLM_TIMEOUT` 默认 30s。
- 输出解析容错：去 markdown 围栏、截取首个 JSON 对象；`bbox` 支持 `{x,y,w,h}`、四元素数组、`"x,y,w,h"` 字符串、键名异常但按序四数；越界坐标夹回屏内；无 bbox 或 w/h≤0 → 返回 None（链继续/失败）。
- 提示词要求模型输出带完整示例的 JSON；对键名/顺序异常仍保留容错解析。

## 示例命令

```bash
# 模板
.venv/bin/python -m phonectl find path/to/template.png --by template
# VLM（智谱 GLM-4.5V 看图）
PHONECTL_VLM_ENABLED=1 PHONECTL_VLM_BASE_URL=https://open.bigmodel.cn/api/paas/v4 \
PHONECTL_VLM_API_KEY=<key> PHONECTL_VLM_MODEL=glm-4.5v PHONECTL_VLM_THINKING=disabled \
  .venv/bin/python -m phonectl find "通用（页面顶部大标题）" --by vlm
# 自动降级（tree 失败会落到 OCR/模板）
.venv/bin/python -m phonectl find "关于本机"
```
