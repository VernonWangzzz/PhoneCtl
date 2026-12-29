"""VLM 兜底定位：多模态模型看截图，返回目标 bbox。默认关闭，需显式开启并计预算。"""
from __future__ import annotations

import base64
import json
import os
from typing import Any, Callable

import httpx

from phonectl.models import BBox, LocateResult, Observation


class VlmBudgetExceeded(RuntimeError):
    pass


class VlmPerceiver:
    name = "vlm"

    def __init__(
        self,
        enabled: bool = False,
        max_calls: int = 5,
        ask: Callable[[bytes, str], dict[str, Any]] | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout: float = 30.0,
    ):
        self.enabled = enabled
        self.max_calls = max_calls
        self.calls = 0
        self._ask = ask
        # VLM 可独立配置（PHONECTL_VLM_*）；未配则回落 PHONECTL_LLM_*
        self.base_url = (
            base_url or os.environ.get("PHONECTL_VLM_BASE_URL")
            or os.environ.get("PHONECTL_LLM_BASE_URL", "")
        ).rstrip("/")
        self.api_key = (
            api_key or os.environ.get("PHONECTL_VLM_API_KEY")
            or os.environ.get("PHONECTL_LLM_API_KEY", "")
        )
        self.model = (
            model or os.environ.get("PHONECTL_VLM_MODEL")
            or os.environ.get("PHONECTL_LLM_MODEL", "")
        )
        self.thinking = os.environ.get("PHONECTL_VLM_THINKING", "")  # 如 "disabled"（GLM-4.5V 看图）
        self.timeout = float(os.environ.get("PHONECTL_VLM_TIMEOUT", timeout))

    @staticmethod
    def _parse_json(text: str) -> dict[str, Any]:
        """容错解析模型输出：去 markdown 围栏 / 截取首个 JSON 对象。"""
        if not isinstance(text, str):
            return {}
        s = text.strip()
        if s.startswith("```"):
            s = s.strip("`").strip()
            if s.lower().startswith("json"):
                s = s[4:].strip()
        try:
            data = json.loads(s)
            if isinstance(data, dict):
                return data
        except Exception:  # noqa: BLE001
            pass
        start, end = s.find("{"), s.rfind("}")
        if start >= 0 and end > start:
            try:
                data = json.loads(s[start:end + 1])
                if isinstance(data, dict):
                    return data
            except Exception:  # noqa: BLE001
                return {}
        return {}

    @staticmethod
    def _bbox_parts(raw: Any) -> dict[str, float] | None:
        """bbox 容错：支持 dict{x,y,w,h}、dict/lists 按序 4 个数、'x,y,w,h' 字符串。"""
        if isinstance(raw, dict):
            if all(k in raw for k in ("x", "y", "w", "h")):
                try:
                    return {k: float(raw[k]) for k in ("x", "y", "w", "h")}
                except (TypeError, ValueError):
                    return None
            vals = list(raw.values())
        elif isinstance(raw, (list, tuple)):
            vals = list(raw)
        elif isinstance(raw, str):
            parts = [p.strip() for p in raw.replace("，", ",").split(",")]
            vals = parts
        else:
            return None
        if len(vals) == 4:
            try:
                x, y, w, h = (float(v) for v in vals)
                return {"x": x, "y": y, "w": w, "h": h}
            except (TypeError, ValueError):
                return None
        return None

    def _default_ask(self, shot: bytes, target: str) -> dict[str, Any]:
        if not self.base_url or not self.api_key or not self.model:
            raise RuntimeError("VLM 未配置：需要 PHONECTL_VLM_* 或 PHONECTL_LLM_* 环境变量")
        b64 = base64.b64encode(shot).decode()
        prompt = (
            "你在手机截图中定位一个 UI 元素。只输出一个 JSON 对象，不要 markdown：\n"
            '{"found": true, "bbox": {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.05}, "confidence": 0.9}\n'
            "bbox 必须是对象，含 x/y/w/h 四个键（归一化 0..1，原点左上，相对整屏）；找不到则 found=false。\n"
            "目标：" + target
        )
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                    ],
                }
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0,
        }
        if self.thinking:
            payload["thinking"] = {"type": self.thinking}
        resp = httpx.post(
            f"{self.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json=payload,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        data = self._parse_json(content)
        if not data:
            raise ValueError(f"VLM 输出不是 JSON: {str(content)[:160]}")
        return data

    def find(
        self, obs: Observation, shot: bytes | None, target: str, **kw: Any
    ) -> LocateResult | None:
        if not self.enabled or not shot or not target:
            return None
        if self.calls >= self.max_calls:
            raise VlmBudgetExceeded(f"VLM 调用预算用尽（max_calls={self.max_calls}）")
        ask = self._ask or self._default_ask
        self.calls += 1
        data = ask(shot, target)
        if not isinstance(data, dict) or not data.get("found"):
            return None
        raw_bbox = self._bbox_parts(data.get("bbox"))
        if not raw_bbox:
            return None
        try:
            x, y, w, h = raw_bbox["x"], raw_bbox["y"], raw_bbox["w"], raw_bbox["h"]
            if w <= 0 or h <= 0:
                return None
            # 容错：越界坐标夹回屏内
            x = max(0.0, min(1.0, x))
            y = max(0.0, min(1.0, y))
            w = max(0.0, min(1.0 - x, w))
            h = max(0.0, min(1.0 - y, h))
            bbox = BBox(x=x, y=y, w=w, h=h)
        except Exception:  # noqa: BLE001
            return None
        conf = float(data.get("confidence", 0.6) or 0.6)
        return LocateResult(
            text=target, bbox=bbox, source="vlm", confidence=round(min(1.0, max(0.0, conf)), 3)
        )
