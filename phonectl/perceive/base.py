"""Perceiver 协议。"""
from __future__ import annotations

from typing import Any, Protocol

from phonectl.models import LocateResult, Observation


class LocateError(LookupError):
    pass


class Perceiver(Protocol):
    name: str

    def find(
        self, obs: Observation, shot: bytes | None, target: str, **kw: Any
    ) -> LocateResult | None: ...
