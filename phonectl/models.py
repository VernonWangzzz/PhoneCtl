"""核心数据模型。所有坐标统一为归一化 0..1，像素换算在 actions/driver 层做。"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class BBox(BaseModel):
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    w: float = Field(ge=0, le=1)
    h: float = Field(ge=0, le=1)

    @field_validator("x", "y", "w", "h")
    @classmethod
    def _finite(cls, v: float) -> float:
        if v != v:  # NaN
            raise ValueError("bbox must be finite")
        return v

    @model_validator(mode="after")
    def _inside_screen(self) -> "BBox":
        if self.x + self.w > 1 + 1e-9 or self.y + self.h > 1 + 1e-9:
            raise ValueError("bbox extends outside 0..1 screen")
        return self


    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2


class Device(BaseModel):
    id: str
    platform: Literal["ios", "android", "harmony", "pc", "web", "unknown"] = "ios"
    name: str = ""
    state: Literal["ready", "busy", "offline", "needs_repair", "locked"] = "ready"
    meta: dict[str, Any] = Field(default_factory=dict)


class LocateResult(BaseModel):
    text: str
    bbox: BBox
    source: Literal["tree", "ocr", "template", "vlm", "xy"]
    confidence: float = Field(default=1.0, ge=0, le=1)
    raw: dict[str, Any] = Field(default_factory=dict)


class Observation(BaseModel):
    device_id: str
    screen_text: str = ""
    nodes: list[dict[str, Any]] = Field(default_factory=list)
    shot_path: str | None = None
    width: int | None = None
    height: int | None = None


class StepResult(BaseModel):
    ok: bool
    verified: bool | None = None
    detail: str = ""
    locate: LocateResult | None = None
    shot_path: str | None = None


class RunResult(BaseModel):
    run_id: str
    device_id: str
    flow: str
    ok: bool
    steps: list[dict[str, Any]] = Field(default_factory=list)
    error: str | None = None
    started_at: str
    finished_at: str
