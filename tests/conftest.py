from __future__ import annotations

import io
from typing import Any

import pytest
from PIL import Image

from phonectl.models import Device, Observation


def make_png(w: int = 402, h: int = 874, color=(255, 255, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()


class FakeDriver:
    platform = "ios"

    def __init__(self, device_id: str = "fake-1", width: int = 402, height: int = 874, nodes=None):
        self.device_id = device_id
        self.width = width
        self.height = height
        self.nodes = nodes if nodes is not None else [
            {"type": "Button", "label": "Menu", "rect": [0, 780, 80, 60]},
            {"type": "Button", "label": "Add To Cart", "rect": [80, 700, 240, 60]},
            {"type": "StaticText", "value": "Pickup 8", "rect": [20, 80, 200, 30]},
        ]
        self.taps: list[tuple[float, float, bool]] = []
        self.swipes: list[tuple[Any, ...]] = []
        self.typed: list[str] = []
        self.launched: list[str] = []
        self.pressed: list[str] = []

    def list_devices(self) -> list[Device]:
        return [Device(id=self.device_id, platform=self.platform, state="ready", name="FakePhone")]

    def observe(self, device_id: str) -> Observation:
        text = " ".join(str(n.get("label") or n.get("value") or "") for n in self.nodes)
        return Observation(
            device_id=device_id,
            screen_text=text,
            nodes=list(self.nodes),
            shot_path=None,
            width=self.width,
            height=self.height,
        )

    def screenshot(self, device_id: str) -> bytes:
        self._shot_n = getattr(self, "_shot_n", 0) + 1
        return make_png(self.width, self.height,
                        color=(250 + (self._shot_n % 2) * 5, 255, 255))

    def tap(self, device_id: str, x: float, y: float, *, norm: bool = True) -> None:
        self.taps.append((x, y, norm))

    def swipe(self, device_id: str, x1: float, y1: float, x2: float, y2: float,
              duration_ms: int = 300, *, norm: bool = True) -> None:
        self.swipes.append((x1, y1, x2, y2, duration_ms, norm))

    def type_text(self, device_id: str, text: str, *, submit: bool = False) -> None:
        self.typed.append(text)
        if submit:
            if not hasattr(self, "typed_submit"):
                self.typed_submit = []
            self.typed_submit.append(text)

    def press(self, device_id: str, key: str) -> None:
        self.pressed.append(key)

    def launch(self, device_id: str, bundle: str) -> None:
        self.launched.append(bundle)

    def screen_size(self, device_id: str) -> tuple[int, int]:
        return self.width, self.height


@pytest.fixture(autouse=True)
def _no_scrcpy_autodownload(monkeypatch):
    """单测不触发 scrcpy-server 网络下载。"""
    monkeypatch.setenv("PHONECTL_SCRCPY_AUTODOWNLOAD", "0")


@pytest.fixture(scope="session")
def postgres_dsn():
    """真实 Postgres DSN（scripts/test-services.sh 提供）；缺 env 或 psycopg 时 skip。"""
    import importlib.util
    import os

    dsn = os.environ.get("PHONECTL_TEST_POSTGRES_DSN", "")
    if not dsn or importlib.util.find_spec("psycopg") is None:
        pytest.skip("需要 PHONECTL_TEST_POSTGRES_DSN 且安装 psycopg（[postgres] extra）")
    yield dsn


@pytest.fixture(scope="session")
def redis_url():
    """真实 Redis URL（scripts/test-services.sh 提供）；缺 env 时 skip。"""
    import os

    url = os.environ.get("PHONECTL_TEST_REDIS_URL", "")
    if not url:
        pytest.skip("需要 PHONECTL_TEST_REDIS_URL（scripts/test-services.sh 启动 redis）")
    yield url


@pytest.fixture
def fake_driver():
    return FakeDriver()
