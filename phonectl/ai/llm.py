"""LLM 客户端：OpenAI 兼容 /chat/completions（DeepSeek、智谱 GLM 均可用）。"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx


class LlmError(RuntimeError):
    pass


def llm_settings_path(data_root: str | Path | None = None) -> Path:
    """客户端 LLM 设置文件：`<data_root>/llm.json`（0600，含 api_key，不入日志/不回显）。"""
    from phonectl import platforms

    if data_root is None:
        raw = os.environ.get("PHONECTL_DATA")
        base = Path(raw).expanduser() if raw else platforms.data_root()
    else:
        base = Path(data_root)
    return base / "llm.json"


def load_llm_settings(data_root: str | Path | None = None) -> dict[str, str]:
    """读 llm.json（缺文件/坏 JSON 返回 {}）。字段：api_key / base_url / model。"""
    p = llm_settings_path(data_root)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: str(data.get(k) or "") for k in ("api_key", "base_url", "model")}


def save_llm_settings(data: dict[str, str], data_root: str | Path | None = None) -> Path:
    """写 llm.json（0600）。空 api_key 表示保留原值；base_url/model 缺省沿用旧值或默认 DeepSeek。"""
    p = llm_settings_path(data_root)
    old = load_llm_settings(data_root)
    api_key = str(data.get("api_key") or "").strip() or old.get("api_key", "")
    base_url = (str(data.get("base_url") or "").strip() or old.get("base_url", "") or "https://api.deepseek.com").rstrip("/")
    model = str(data.get("model") or "").strip() or old.get("model", "") or "deepseek-chat"
    payload = {"api_key": api_key, "base_url": base_url, "model": model}
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return p


def llm_settings_public(data_root: str | Path | None = None) -> dict[str, Any]:
    """给 HTTP/UI 的安全视图：不回显 api_key，只给 configured 与尾 4 位。"""
    s = load_llm_settings(data_root)
    key = s.get("api_key", "")
    env_key = os.environ.get("PHONECTL_LLM_API_KEY") or os.environ.get("DEEPSEEK_API_KEY") or ""
    configured = bool(key or env_key)
    tail = (key or env_key)[-4:] if configured else ""
    return {
        "configured": configured,
        "source": "file" if key else ("env" if env_key else ""),
        "base_url": s.get("base_url", "") or os.environ.get("PHONECTL_LLM_BASE_URL", "") or os.environ.get("DEEPSEEK_BASE_URL", ""),
        "model": s.get("model", "") or os.environ.get("PHONECTL_LLM_MODEL", "") or ("deepseek-chat" if configured else ""),
        "key_tail": tail,
    }


@dataclass
class LlmConfig:
    base_url: str
    api_key: str
    model: str
    timeout: float = 30.0

    @classmethod
    def from_env(cls) -> "LlmConfig":
        """优先 PHONECTL_LLM_*；其次 `<data_root>/llm.json`（客户端设置界面写入）；再回落 DeepSeek env。"""
        base = os.environ.get("PHONECTL_LLM_BASE_URL", "").rstrip("/")
        key = os.environ.get("PHONECTL_LLM_API_KEY", "")
        model = os.environ.get("PHONECTL_LLM_MODEL", "")
        if not (base and key and model):
            f = load_llm_settings()
            base = base or f.get("base_url", "").rstrip("/")
            key = key or f.get("api_key", "")
            model = model or f.get("model", "")
        ds_key = os.environ.get("DEEPSEEK_API_KEY", "")
        if not (base and key and model) and (ds_key or key):
            base = base or os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
            key = key or ds_key
            model = model or "deepseek-chat"
        if not (base and key and model):
            raise LlmError(
                "LLM 未配置：需要 PHONECTL_LLM_BASE_URL / PHONECTL_LLM_API_KEY / PHONECTL_LLM_MODEL"
                "（或 DEEPSEEK_API_KEY + DEEPSEEK_BASE_URL，或客户端「AI 设置」里填写）"
            )
        return cls(base_url=base, api_key=key, model=model,
                   timeout=float(os.environ.get("PHONECTL_LLM_TIMEOUT", "60")))


class LlmClient:
    def __init__(self, cfg: LlmConfig):
        self.cfg = cfg

    def chat_completion(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
                        temperature: float = 0.0) -> dict[str, Any]:
        """返回 assistant message（含 content 与可能的 tool_calls）。"""
        payload: dict[str, Any] = {"model": self.cfg.model, "messages": messages,
                                   "temperature": temperature}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        try:
            resp = httpx.post(
                f"{self.cfg.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.cfg.api_key}"},
                json=payload,
                timeout=self.cfg.timeout,
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise LlmError(f"LLM 调用失败: {type(exc).__name__}: {exc}") from exc
        try:
            msg = dict(data["choices"][0]["message"])
        except Exception as exc:  # noqa: BLE001
            raise LlmError(f"LLM 响应缺 choices[0].message: {str(data)[:200]}") from exc
        usage = data.get("usage")
        if isinstance(usage, dict):
            msg["_usage"] = usage  # run_agent 用于 token 预算统计（不会回传 API）
        return msg

    def chat_json(self, system: str, user: str) -> dict[str, Any]:
        payload = {
            "model": self.cfg.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0,
        }
        try:
            resp = httpx.post(
                f"{self.cfg.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.cfg.api_key}"},
                json=payload,
                timeout=self.cfg.timeout,
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
        except Exception as exc:  # noqa: BLE001
            raise LlmError(f"LLM 调用失败: {type(exc).__name__}: {exc}") from exc
        for attempt in range(2):
            try:
                data = json.loads(content)
                if isinstance(data, dict):
                    return data
            except Exception:  # noqa: BLE001
                pass
            if attempt == 0:
                # 解析失败重试一次（更严格的提示）
                return self.chat_json(system, user + "\n\n只输出一个合法 JSON 对象，不要任何解释。")
        raise LlmError(f"LLM 输出不是 JSON 对象: {str(content)[:200]}")
