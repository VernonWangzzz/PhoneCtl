"""感知降级链：tree → ocr → template → vlm，命中即返回。"""
from __future__ import annotations

from typing import Any

from phonectl.models import LocateResult, Observation
from phonectl.perceive.base import LocateError, Perceiver


class PerceiveChain:
    def __init__(self, perceivers: list[Perceiver], min_conf: float = 0.55):
        self.perceivers = list(perceivers)
        self.min_conf = min_conf

    def names(self) -> list[str]:
        return [p.name for p in self.perceivers]

    def locate(
        self,
        obs: Observation,
        shot: bytes | None,
        target: str,
        *,
        by: str = "auto",
        **kw: Any,
    ) -> LocateResult:
        if by == "auto":
            order = self.perceivers
        else:
            order = [p for p in self.perceivers if p.name == by]
            if not order:
                raise LocateError(f"没有名为 {by!r} 的感知器（可用: {', '.join(self.names())}）")
        tried: list[str] = []
        low_conf: list[tuple[str, float]] = []
        for p in order:
            tried.append(p.name)
            try:
                r = p.find(obs, shot, target, **kw)
            except Exception as exc:  # noqa: BLE001
                # 单级失败不阻断降级链，但不吞掉原因
                low_conf.append((f"{p.name}:error:{type(exc).__name__}", 0.0))
                continue
            if r is None:
                continue
            if r.confidence >= self.min_conf:
                return r
            low_conf.append((p.name, r.confidence))
        raise LocateError(
            f"定位失败 {target!r}；tried={tried}；below_threshold={low_conf}"
        )
