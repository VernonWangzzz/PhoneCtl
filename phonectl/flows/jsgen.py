"""流程 / 录制结果 → 主机侧 JS 脚本（`phonectl host-js` 可直接运行，2026-12-23）。

映射（target=host）与流程引擎的差异（如实）：
- `tap/tapc/tapn/click_text` → `_click(text)`：先 `clickText(text, 0)`（无障碍树精确/包含），未命中再用 `ocr()` 文本块中心点击兜底（需 macOS Vision）；引擎的定位链还含 template/VLM，脚本不含。
- `wait` → `_wait(text, timeout_ms)`：`waitText` 树文本 + OCR 文本块兜底。
- `expect` → `_has(text)`：`screenText()` + OCR 文本块兜底，未命中抛错。
- `observe [text]` → 只打印 `screenText()` 前 80 字（不落证据截图）；带 text 时做断言。
- `tapxy x y` → `screenSize()` 得宽高后归一化 `tap(x/w, y/h)`，保留越界检查。
- `type text` / `type text @field` → `text(...)`；`@field` 先 `click({className: "TextField|TextView|SearchField"}, 0)` 再输入（找不到抛错）。
- `swipe up|down|left|right` → 引擎同一组归一化向量；要求方向为字面量。
- `back` → `press("back")` + `sleep(600)`；`logbox/dismisslogbox` → 屏幕文本含 logbox/warning/console 时点 LOGBOX_TAP（归一化坐标）。
- `log/sleep/launch` 直接映射；`{{var}}` 变成 `_v("var")`（默认值来自 flow.variables，`params` 覆盖）；`retry`/`on_error: continue` 映射为 `_retry` / try-catch。
- `click_image`（模板找图）主机 JS 无对应 API → **生成期直接报错**，不生成静默跑偏的脚本。
"""
from __future__ import annotations

import json
from typing import Any

from phonectl.flows.engine import LOGBOX_TAP, SWIPE_VECTORS
from phonectl.flows.schema import VAR_RE, Flow, FlowError, Step


class JSGenError(ValueError):
    pass


def _js_str(s: str) -> str:
    return json.dumps(str(s), ensure_ascii=False)


def _is_number(s: str) -> bool:
    s = str(s)
    if not s:
        return False
    try:
        float(s)
    except ValueError:
        return False
    return True


def _expr(text: str, declared: set[str], where: str) -> str:
    """把含 {{var}} 的文本转成 ES5 字符串表达式。"""
    parts: list[str] = []
    last = 0
    for m in VAR_RE.finditer(text):
        if m.start() > last:
            parts.append(_js_str(text[last:m.start()]))
        key = m.group(1)
        if key not in declared:
            raise JSGenError(f"{where}: 变量 {{{{{key}}}}} 未在 flow.variables 声明")
        parts.append(f"_v({_js_str(key)})")
        last = m.end()
    if last < len(text) or not parts:
        parts.append(_js_str(text[last:]))
    return parts[0] if len(parts) == 1 else "(" + " + ".join(parts) + ")"


_PRELUDE = r"""  function _v(name) {
    if (!Object.prototype.hasOwnProperty.call(_VARS, name)) {
      throw new Error("变量未提供: " + name);
    }
    return String(_VARS[name]);
  }
  function _findOcr(t) {
    var needle = String(t).toLowerCase();
    var blocks;
    try { blocks = ocr() || []; } catch (e) { return null; }
    var i;
    for (i = 0; i < blocks.length; i++) {
      if (String(blocks[i].text || "").toLowerCase() === needle) return blocks[i];
    }
    for (i = 0; i < blocks.length; i++) {
      if (String(blocks[i].text || "").toLowerCase().indexOf(needle) >= 0) return blocks[i];
    }
    return null;
  }
  function _ocrTap(t) {
    var b = _findOcr(t);
    if (!b || !b.bbox) return false;
    tap(b.bbox.x + b.bbox.w / 2, b.bbox.y + b.bbox.h / 2);
    return true;
  }
  function _click(t, timeoutMs) {
    if (!String(t)) throw new Error("点击目标为空");
    var waitMs = timeoutMs === undefined ? 0 : timeoutMs;
    if (clickText(t, waitMs)) return true;
    if (_ocrTap(t)) return true;
    throw new Error("点不到: " + t);
  }
  function _has(t) {
    var s = String(screenText() || "").toLowerCase();
    if (s.indexOf(String(t).toLowerCase()) >= 0) return true;
    return _findOcr(t) !== null;
  }
  function _wait(t, timeoutMs) {
    var ms = timeoutMs === undefined ? 6000 : timeoutMs;
    if (waitText(t, ms)) return true;
    return _findOcr(t) !== null;
  }
  function _typeField(payload) {
    var classes = ["TextField", "TextView", "SearchField"];
    var hit = false;
    for (var i = 0; i < classes.length; i++) {
      if (click({ className: classes[i] }, 0)) { hit = true; break; }
    }
    if (!hit) throw new Error("type @field：页面上找不到 TextField");
    sleep(400);
    text(payload);
  }
  function _retry(times, intervalMs, fn) {
    var attempts = 1 + Math.max(0, times | 0);
    var last;
    for (var i = 0; i < attempts; i++) {
      try { return fn(); } catch (e) { last = e; if (i < attempts - 1) sleep(intervalMs); }
    }
    throw last;
  }
"""


def _step_js(step: Step, idx: int, declared: set[str]) -> str:
    op = step.op
    where = f"第 {idx} 步 ({op})"
    args = list(step.args)
    lines: list[str] = []

    if op == "log":
        lines.append(f"console.log({_expr(step.text, declared, where)});")
    elif op == "sleep":
        val = args[0] if args else "1.0"
        if not _is_number(val):
            raise JSGenError(f"{where}: sleep 参数需为数字字面量，收到 {val!r}")
        lines.append(f"sleep({float(val) * 1000:.0f});")
    elif op == "launch":
        bundle_src = " ".join(args) if args else step.text
        if not bundle_src:
            raise JSGenError(f"{where}: launch 缺少 bundle id")
        lines.append(f"launch({_expr(bundle_src, declared, where)});")
        lines.append("sleep(1000);")
    elif op in ("tap", "tapc", "tapn", "click_text"):
        if not step.text:
            raise JSGenError(f"{where}: 缺少点击目标文字")
        lines.append(f"_click({_expr(step.text, declared, where)});")
    elif op == "click_image":
        raise JSGenError(
            f"{where}: 主机侧 JS 没有模板找图 API，无法生成 click_image 步骤（{step.text!r}）；"
            "请改成文字步骤（tap/wait）或改用流程引擎执行"
        )
    elif op == "tapxy":
        x, y = args[0], args[1]
        lines.append("(function () {")
        lines.append("  var sz = screenSize();")
        lines.append(f"  var x = {float(x)}, y = {float(y)};")
        lines.append('  if (!(x >= 0 && x <= sz.width && y >= 0 && y <= sz.height)) {')
        lines.append('    throw new Error("tapxy 越界 (" + x + "," + y + ") 不在 0.." + sz.width + "×0.." + sz.height);')
        lines.append("  }")
        lines.append("  tap(x / sz.width, y / sz.height);")
        lines.append("})();")
    elif op == "type":
        field = bool(args) and args[-1] == "@field"
        if field:
            raw = step.text
            payload_raw = raw[: -len("@field")].rstrip() if raw.endswith("@field") else " ".join(args[:-1])
            lines.append(f"_typeField({_expr(payload_raw, declared, where)});")
        else:
            lines.append(f"text({_expr(step.text, declared, where)});")
    elif op == "expect":
        if not step.text:
            raise JSGenError(f"{where}: expect 缺少目标文字")
        lines.append(f'if (!_has({_expr(step.text, declared, where)})) {{')
        lines.append(f'  throw new Error("expect 失败: 未出现 " + {_expr(step.text, declared, where)});')
        lines.append("}")
    elif op == "wait":
        target_args = list(args)
        timeout = step.timeout if step.timeout is not None else 6.0
        if target_args and _is_number(target_args[-1]):
            timeout = float(target_args[-1])
            target_args = target_args[:-1]
        target_raw = " ".join(target_args) if target_args else step.text
        if not target_raw:
            raise JSGenError(f"{where}: wait 缺少目标文字")
        ms = int(float(timeout) * 1000)
        lines.append(f"if (!_wait({_expr(target_raw, declared, where)}, {ms})) {{")
        lines.append(f'  throw new Error("wait 超时: " + {_expr(target_raw, declared, where)});')
        lines.append("}")
    elif op == "observe":
        lines.append('console.log("文本: " + String(screenText() || "").slice(0, 80));')
        if step.text:
            lines.append(f'if (!_has({_expr(step.text, declared, where)})) {{')
            lines.append(f'  throw new Error("observe 断言失败: 未出现 " + {_expr(step.text, declared, where)});')
            lines.append("}")
    elif op == "swipe":
        direction = args[0] if args else "up"
        vec = SWIPE_VECTORS.get(direction)
        if not vec:
            raise JSGenError(f"{where}: swipe 方向必须是字面量 up/down/left/right，收到 {direction!r}")
        lines.append(f"swipe({vec[0]}, {vec[1]}, {vec[2]}, {vec[3]}, 300);")
    elif op == "back":
        lines.append('press("back");')
        lines.append("sleep(600);")
    elif op in ("logbox", "dismisslogbox"):
        lines.append("(function () {")
        lines.append('  var s = String(screenText() || "").toLowerCase();')
        lines.append('  if (s.indexOf("logbox") >= 0 || s.indexOf("warning") >= 0 || s.indexOf("console") >= 0) {')
        lines.append(f"    tap({LOGBOX_TAP[0]}, {LOGBOX_TAP[1]});")
        lines.append("  }")
        lines.append("})();")
    else:
        raise JSGenError(f"{where}: 未支持的 op {op!r}")
    return "\n".join("  " + ln for ln in lines)


def flow_to_js(flow: Flow, *, comment: str | None = None) -> str:
    declared = set(flow.variables)
    # 先全部生成步骤，遇到不支持的 op 立即失败（不产出半截脚本）
    bodies: list[str] = []
    for idx, step in enumerate(flow.steps, 1):
        label = step.note or step.text or step.op
        bodies.append(f"  // {idx}. {step.op} {label}".rstrip())
        body = _step_js(step, idx, declared)
        if step.retry and (step.retry.times > 0 or step.retry.interval):
            body = f"  _retry({step.retry.times}, {int(step.retry.interval * 1000)}, function () {{\n" \
                   f"{_step_js(step, idx, declared)}\n  }});"
        if step.on_error == "continue":
            body = ("  try {\n" + "\n".join("  " + ln for ln in body.splitlines()) +
                    "\n  } catch (e) { console.log(\"[warn] 第 " + str(idx) + " 步失败已跳过: \" + e); }")
        bodies.append(body)

    head = [
        "// 由 phone-ctl flow-js 生成（target=host，可直接用 `phonectl host-js --file <本文件>` 运行）",
        f"// 流程: {flow.name}" + (f" — {flow.description}" if flow.description else ""),
        "// 差异（如实）：定位只用无障碍树 + OCR 文本块（无 template/VLM）；不落证据截图；observe 只打印文本。",
        "// 变量默认值在 _VARS，运行时 --params JSON 覆盖（值转字符串）。",
    ]
    if comment:
        head.append("// " + comment.replace("\n", " "))
    vars_json = json.dumps({str(k): str(v) for k, v in flow.variables.items()}, ensure_ascii=False)
    lines = head + [
        "(function () {",
        "  'use strict';",
        f"  var _VARS = {vars_json};",
        "  if (typeof params === 'object' && params) {",
        "    for (var _k in params) {",
        "      if (Object.prototype.hasOwnProperty.call(params, _k)) _VARS[_k] = String(params[_k]);",
        "    }",
        "  }",
        _PRELUDE.rstrip("\n"),
        *bodies,
        "})();",
        "",
    ]
    return "\n".join(lines)


def flow_to_js_from_file(path: Any, name: str) -> str:
    from phonectl.flows.schema import load_flows_file

    try:
        flows = load_flows_file(path)
    except FlowError as exc:
        raise JSGenError(f"流程校验失败: {exc}") from exc
    if name not in flows:
        raise JSGenError(f"找不到流程 {name!r}（可用: {', '.join(sorted(flows)) or '无'}）")
    return flow_to_js(flows[name])
