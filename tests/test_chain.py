import pytest

from phonectl.models import BBox, LocateResult, Observation
from phonectl.perceive.base import LocateError
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from tests.conftest import FakeDriver


class StubPerceiver:
    def __init__(self, name, conf):
        self.name = name
        self.conf = conf
        self.calls = 0

    def find(self, obs, shot, target, **kw):
        self.calls += 1
        if self.conf is None:
            return None
        return LocateResult(text=target, bbox=BBox(x=0, y=0, w=0.1, h=0.1), source=self.name, confidence=self.conf)


def obs():
    return Observation(device_id="d1", width=402, height=874)


def test_falls_through_when_below_threshold():
    a, b = StubPerceiver("tree", 0.4), StubPerceiver("ocr", 0.9)
    # 注意 LocateResult.source 限定枚举，Stub 用 tree/ocr 合法
    chain = PerceiveChain([a, b], min_conf=0.55)
    r = chain.locate(obs(), None, "Add To Cart")
    assert r.source == "ocr"
    assert a.calls == 1 and b.calls == 1


def test_force_by_name_only_calls_that_perceiver():
    a, b = StubPerceiver("tree", 0.9), StubPerceiver("ocr", 0.9)
    chain = PerceiveChain([a, b])
    r = chain.locate(obs(), None, "x", by="ocr")
    assert r.source == "ocr" and a.calls == 0


def test_unknown_by_raises():
    chain = PerceiveChain([StubPerceiver("tree", 0.9)])
    with pytest.raises(LocateError):
        chain.locate(obs(), None, "x", by="vlm")


def test_all_fail_lists_tried():
    chain = PerceiveChain([StubPerceiver("tree", 0.3), StubPerceiver("ocr", None)])
    with pytest.raises(LocateError) as ei:
        chain.locate(obs(), None, "zzz")
    assert "tree" in str(ei.value) and "ocr" in str(ei.value)


def test_tree_perceiver_hits(fake_driver):
    chain = PerceiveChain([TreePerceiver()])
    o = fake_driver.observe("fake-1")
    r = chain.locate(o, None, "Add To Cart")
    assert r.source == "tree" and r.confidence == 1.0
    # rect [80,700,240,60] / 402x874 → 中心约 (0.497, 0.835)
    assert abs(r.bbox.cx - (80 + 120) / 402) < 1e-3
    assert abs(r.bbox.cy - (700 + 30) / 874) < 1e-3


def test_tree_perceiver_substring_and_miss(fake_driver):
    chain = PerceiveChain([TreePerceiver()])
    o = fake_driver.observe("fake-1")
    r = chain.locate(o, None, "Pickup")
    assert r.source == "tree" and 0.8 <= r.confidence < 1.0
    with pytest.raises(LocateError):
        chain.locate(o, None, "totally-not-there")
