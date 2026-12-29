"""自然语言 → Flow：模型输出必须过 schema 校验，不通过回喂错误重试一次。"""
from __future__ import annotations

import json
from typing import Any

from phonectl.flows.schema import OPS, Flow, FlowError, parse_flow


class NL2FlowError(RuntimeError):
    pass


SYSTEM_PROMPT = f"""你是手机自动化流程生成器。把用户的中文需求变成电话-ctl 流程 JSON。

只输出一个 JSON 对象，结构：
{{"name": "短横线英文名", "description": "一句话", "variables": {{"bundle": "com.example.app"}},
  "steps": ["launch {{{{bundle}}}}", "tap Menu", "observe"]}}

可用 op（只能用这些）：
- launch <bundle>            启动 App
- tap <label> / tapc <子串> / tapn <name>   按无障碍标签点按
- tapxy <x> <y>              按 iPhone point 坐标点按（元素不在无障碍树里时才用）
- type <文本> [@field]       输入文本；@field 表示先点 TextField
- wait <子串> [秒]           等待文案出现（默认 6 秒）
- observe [期望子串]         记录证据（截图+节点）
- expect <子串>              断言当前页含该文案
- swipe up|down|left|right   手势
- back                       返回上一级
- logbox                     检测到 LogBox 警告条才点掉（否则跳过）
- sleep <秒>
- log <文本>
- click_text <文本>          走感知链定位（树→OCR→找图）后点按
- click_image <模板.png>     找图后点按

约束：
- 变量引用写 {{{{var}}}}，必须在 variables 里声明（bundle 默认 "com.example.app"）。
- 不确定的元素坐标不要编造；优先 tap/tapc/click_text。
- 写完只返回 JSON，不要 markdown 代码块。"""


def render_flow_dict(flow: Flow) -> dict[str, Any]:
    """Flow 对象 → 可写回流程文件的人类可读 dict。"""
    steps: list[Any] = []
    for st in flow.steps:
        line = f"{st.op} {st.text}".strip()
        if st.note or st.retry or st.on_error != "fail" or st.timeout is not None:
            item: dict[str, Any] = {"op": line}
            if st.note:
                item["note"] = st.note
            if st.retry:
                item["retry"] = st.retry.model_dump()
            if st.on_error != "fail":
                item["on_error"] = st.on_error
            if st.timeout is not None:
                item["timeout"] = st.timeout
            steps.append(item)
        else:
            steps.append(line)
    out: dict[str, Any] = {"name": flow.name, "description": flow.description}
    if flow.variables:
        out["variables"] = flow.variables
    out["steps"] = steps
    if flow.watch:
        out["watch"] = flow.watch
    return out


def generate_flow(
    text: str,
    client: Any,
    *,
    name: str = "ai-flow",
    extra_vars: dict[str, str] | None = None,
    history: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """调用模型生成并校验；返回可写入流程文件的 dict（含 Flow）。"""
    user = text
    if history:
        user = "已有流程：\n" + json.dumps(history, ensure_ascii=False) + "\n\n修改要求：" + text
    convo = user
    last_err = ""
    for attempt in range(2):
        data = client.chat_json(SYSTEM_PROMPT, convo)
        if not isinstance(data, dict):
            data = {}
        if "steps" not in data and isinstance(data.get("flow"), dict):
            data = data["flow"]
        data.setdefault("name", name)
        try:
            flow = parse_flow(data, extra_vars)
            if flow.name != name and name != "ai-flow":
                flow = flow.model_copy(update={"name": name})
            return {"flow": flow, "dict": render_flow_dict(flow), "attempts": attempt + 1}
        except FlowError as exc:
            last_err = str(exc)
            if attempt == 0:
                convo = f"{user}\n\n上一次输出不合法：{last_err}\n请修正后重新只输出 JSON。"
    raise NL2FlowError(f"模型输出两次都未通过校验：{last_err}")
