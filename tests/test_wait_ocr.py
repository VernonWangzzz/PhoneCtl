from __future__ import annotations

from phonectl.config import Config
from phonectl.flows.engine import FlowEngine
from phonectl.flows.schema import parse_flow
from phonectl.models import BBox, LocateResult
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from tests.conftest import FakeDriver


class FakeOcr:
    """节点树没有文本时，OCR 兜底能找到 Menu。"""

    name = "ocr"

    def find(self, obs, shot, target, **kw):
        if target == "Menu":
            return LocateResult(text="Menu", bbox=BBox(x=0.3, y=0.9, w=0.1, h=0.05),
                                source="ocr", confidence=0.9)
        return None


def make_engine(tmp_path, nodes):
    drv = FakeDriver(nodes=nodes)
    chain = PerceiveChain([TreePerceiver(), FakeOcr()])
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg.ensure_dirs()
    return FlowEngine(drv, chain, cfg), drv


def test_wait_falls_back_to_ocr(tmp_path):
    engine, _ = make_engine(tmp_path, nodes=[])
    res = engine.run("fake-1", parse_flow({"name": "t", "steps": ["wait Menu 1"]}))
    assert res.ok, res.error
    res2 = engine.run("fake-1", parse_flow({"name": "t", "steps": ["expect NOPE"]}))
    assert res2.ok is False


def test_expect_and_observe_use_ocr_fallback(tmp_path):
    engine, _ = make_engine(tmp_path, nodes=[])
    assert engine.run("fake-1", parse_flow({"name": "t", "steps": ["expect Menu"]})).ok is True
    assert engine.run("fake-1", parse_flow({"name": "t", "steps": ["observe Menu"]})).ok is True
