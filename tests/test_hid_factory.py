"""tests/test_hid_factory.py — PHONECTL_HID_DEVICES 解析/装配/采集源与 flow 无节点树回退。"""
from __future__ import annotations

import base64
import json

import pytest

from phonectl.config import Config
from phonectl.devices.capture import FileCapture, StaticCapture
from phonectl.devices.capture_avf import OpenCvCapture
from phonectl.devices.drivers.base import DriverError
from phonectl.devices.hid_calibration import CalibrationStore
from phonectl.devices.hid_factory import build_hid_driver, parse_hid_devices
from phonectl.flows.engine import FlowEngine, StepFailure
from phonectl.flows.schema import Flow, Step
from phonectl.models import BBox, LocateResult, Observation
from phonectl.perceive.base import LocateError, Perceiver
from phonectl.perceive.chain import PerceiveChain

JPEG = b"\xff\xd8\xff\xe0fake\xff\xd9"


class FakeTransport:
    def __init__(self):
        self.calls = []

    def call(self, cmd, timeout=None):
        self.calls.append(dict(cmd))
        return {"ok": True, "firmware": "fake"}

    def close(self):
        pass

    def connect(self):
        pass


def _cfg(tmp_path):
    state = tmp_path / "iphone-use-state"
    state.mkdir(parents=True)
    (state / "config.json").write_text(json.dumps({"udid": "WDA-UDID"}))
    return Config(data_root=tmp_path / "data", templates_dir=tmp_path, profiles_dir=tmp_path,
                  iphone_use_state=state)


def test_parse_formats_and_validation():
    d = parse_hid_devices(json.dumps({
        "UDID-L": {"name": "TestPhoneB", "port": "/dev/cu.usb1", "screen_w": 1170, "screen_h": 2532}}))
    assert d["UDID-L"]["name"] == "TestPhoneB" and d["UDID-L"]["port"] == "/dev/cu.usb1"
    assert d["UDID-L"]["capture"] == {"kind": "avf", "index": 0}
    lst = parse_hid_devices(json.dumps([
        {"id": "A", "port": "/dev/a", "capture": {"kind": "file", "path": "/tmp/x.jpg"}}]))
    assert lst["A"]["screen_w"] == 1170 and lst["A"]["capture"]["kind"] == "file"
    assert parse_hid_devices("") == {}
    for bad in ("not-json", '"str"', '{"A":{}}', '[{"port":"/x"}]',
                '{"A":{"port":"/d","screen_w":0}}', '{"A":{"port":"/d","capture":"x"}}'):
        with pytest.raises(DriverError):
            parse_hid_devices(bad)


def test_build_driver_auto_identity_calibration_and_routes(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    raw = json.dumps({"UDID-L": {"name": "TestPhoneB", "port": "/dev/cu.fake",
                                 "screen_w": 1000, "screen_h": 2000}})
    transports = []

    def tr(port):
        t = FakeTransport()
        transports.append((port, t))
        return t

    d = build_hid_driver(cfg, raw=raw, transport_factory=tr,
                         capture_factory=lambda e, u: StaticCapture(JPEG))
    assert d is not None
    assert [x.id for x in d.list_devices()] == ["UDID-L"]
    assert transports[0][0] == "/dev/cu.fake"
    store = CalibrationStore(tmp_path / "data" / "hid")
    cal = store.load("UDID-L")
    assert cal is not None and (cal.screen_w, cal.screen_h) == (1000, 2000)
    d.tap("UDID-L", 0.5, 0.5)
    assert transports[0][1].calls[-1] == {"cmd": "tap", "x": 500, "y": 1000, "ms": 0}
    assert d.screenshot_jpeg("UDID-L") == JPEG


def test_build_driver_env_switch_and_noop_when_unset(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    monkeypatch.delenv("PHONECTL_HID_DEVICES", raising=False)
    assert build_hid_driver(cfg) is None
    monkeypatch.setenv("PHONECTL_HID_DEVICES", json.dumps({
        "UDID-L": {"port": "/dev/x", "capture": {"kind": "static", "frame_b64": base64.b64encode(JPEG).decode()}}}))
    d = build_hid_driver(cfg, transport_factory=lambda p: FakeTransport())
    assert d is not None and d.screenshot("UDID-L") == JPEG


def test_wda_hid_conflict_rejected(tmp_path):
    cfg = _cfg(tmp_path)
    with pytest.raises(DriverError, match="二选一"):
        build_hid_driver(cfg, raw=json.dumps({"WDA-UDID": {"port": "/dev/x"}}),
                         transport_factory=lambda p: FakeTransport(),
                         capture_factory=lambda e, u: StaticCapture(JPEG))


def test_unsupported_capture_kind_clear_error(tmp_path):
    cfg = _cfg(tmp_path)
    with pytest.raises(DriverError, match="quicktime"):
        build_hid_driver(cfg, raw=json.dumps({"U": {"port": "/dev/x", "capture": {"kind": "quicktime"}}}),
                         transport_factory=lambda p: FakeTransport())


def test_file_capture(tmp_path):
    p = tmp_path / "f.jpg"
    p.write_bytes(JPEG)
    c = FileCapture(p)
    assert c.frame_jpeg() == JPEG and c.calls == 1
    p.unlink()
    with pytest.raises(Exception, match="画面文件不存在"):
        c.frame_jpeg()
    c.close()


class _FakeCap:
    def __init__(self, ok=True):
        self.ok = ok
        self.released = False

    def isOpened(self):
        return self.ok

    def read(self):
        if not self.ok:
            return False, None
        return True, "frame"

    def release(self):
        self.released = True


class _FakeCv2:
    CAP_AVFOUNDATION = 1000
    IMWRITE_JPEG_QUALITY = 1

    def __init__(self, ok=True):
        self.ok = ok
        self.args = None

    def VideoCapture(self, index, *args, **kw):
        self.args = (index, args)
        return _FakeCap(self.ok)

    def imencode(self, ext, frame, params):
        return True, type("Enc", (), {"tobytes": lambda self: JPEG})()


def test_opencv_capture_success_and_failure():
    cv = _FakeCv2()
    cap = OpenCvCapture(1, cv2_module=cv, warmup_frames=1)
    assert cap.frame_jpeg(70) == JPEG
    assert cv.args[0] == 1
    cap.close()
    cap2 = OpenCvCapture(0, cv2_module=_FakeCv2(False), warmup_frames=1)
    with pytest.raises(Exception, match="未打开"):
        cap2.frame_jpeg()


class _FakeOcr(Perceiver):
    name = "ocr"

    def __init__(self, hit=True):
        self.hit = hit
        self.calls = []

    def find(self, obs, shot, target, **kw):
        self.calls.append((target, obs, bool(shot)))
        if not self.hit:
            return None
        return LocateResult(text=target, bbox=BBox(x=0.4, y=0.3, w=0.2, h=0.1),
                            source="ocr", confidence=0.95)


def _flow_driver(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    monkeypatch.setenv("PHONECTL_HID_DEVICES", json.dumps({"UDID-L": {"port": "/dev/x"}}))
    d = build_hid_driver(cfg, transport_factory=lambda p: FakeTransport(),
                         capture_factory=lambda e, u: StaticCapture(JPEG),
                         ocr_fn=lambda b: "设置 通用 关于本机")
    assert d is not None
    return cfg, d


def test_flow_click_text_via_ocr_without_tree(tmp_path, monkeypatch):
    cfg, drv = _flow_driver(tmp_path, monkeypatch)
    ocr = _FakeOcr()
    eng = FlowEngine(drv, PerceiveChain([ocr]), cfg)
    flow = Flow(name="hid-click", steps=[Step(op="click_text", text="设置")])
    res = eng.run("UDID-L", flow, run_id="hid-click-1")
    assert res.ok is True
    assert ocr.calls and ocr.calls[0][0] == "设置"
    # 点击坐标 = OCR bbox 中心 (0.5, 0.35) * 校准分辨率 1170x2532
    tr = drv._transport("UDID-L")
    assert tr.calls[-1]["cmd"] == "tap"
    assert tr.calls[-1]["x"] == round(0.5 * 1170) and tr.calls[-1]["y"] == round(0.35 * 2532)


def test_flow_observe_expect_uses_ocr_screen_text(tmp_path, monkeypatch):
    cfg, drv = _flow_driver(tmp_path, monkeypatch)
    eng = FlowEngine(drv, PerceiveChain([_FakeOcr()]), cfg)
    flow = Flow(name="hid-expect", steps=[Step(op="expect", text="关于本机")])
    assert eng.run("UDID-L", flow, run_id="hid-expect-1").ok is True


def test_flow_tree_selector_and_at_field_rejected_clearly(tmp_path, monkeypatch):
    cfg, drv = _flow_driver(tmp_path, monkeypatch)
    eng = FlowEngine(drv, PerceiveChain([_FakeOcr()]), cfg)
    with pytest.raises(LocateError, match="无节点树"):
        eng._locate("UDID-L", "设置", by="tree")
    flow = Flow(name="hid-field", steps=[Step(op="type", text="abc", args=["@field"])])
    res = eng.run("UDID-L", flow, run_id="hid-field-1")
    assert res.ok is False
    assert "无节点树" in (res.error or "")


def test_parse_control_pointer_transport_schema():
    d = parse_hid_devices(json.dumps({"A": {"port": "/dev/x"}}))
    e = d["A"]
    assert e["control"] == "ble" and e["pointer"] == {"mode": "relative", "settle_ms": 0}
    assert e["transport"] == {"kind": "serial", "baudrate": 115200}
    assert e["capture"] == {"kind": "avf", "index": 0}
    d2 = parse_hid_devices(json.dumps({"B": {"control": "otg", "port": "/dev/y",
                                             "pointer": {"mode": "absolute", "settle_ms": 50},
                                             "transport": {"kind": "serial", "baudrate": 9600}}}))
    assert d2["B"]["control"] == "otg" and d2["B"]["pointer"]["mode"] == "absolute"
    assert d2["B"]["pointer"]["settle_ms"] == 50 and d2["B"]["transport"]["baudrate"] == 9600
    # coredevice/wincenter 不需要 port
    d3 = parse_hid_devices(json.dumps({"C": {"control": "coredevice"}, "D": {"control": "wincenter"}}))
    assert d3["C"]["port"] == "" and d3["D"]["base_url"] == "http://127.0.0.1:8019"
    for bad in (
        {"A": {"control": "ble"}},
        {"A": {"port": "/dev/x", "control": "wat"}},
        {"A": {"port": "/dev/x", "pointer": {"mode": "wat"}}},
        {"A": {"port": "/dev/x", "pointer": {"mode": "relative", "settle_ms": -1}}},
        {"A": {"port": "/dev/x", "transport": {"kind": "wat"}}},
        {"A": {"port": "/dev/x", "transport": {"kind": "serial", "baudrate": 0}}},
    ):
        with pytest.raises(DriverError):
            parse_hid_devices(json.dumps(bad))


def test_build_coredevice_and_wincenter_construct(tmp_path):
    cfg = _cfg(tmp_path)
    d = build_hid_driver(cfg, raw=json.dumps({"U": {"control": "coredevice"}}),
                         capture_factory=lambda e, u: StaticCapture(JPEG))
    assert d is not None and type(d._transport("U")).__name__ == "CoreDeviceHidTransport"
    d2 = build_hid_driver(cfg, raw=json.dumps({"U2": {"control": "wincenter",
                                                      "base_url": "http://127.0.0.1:9999"}}),
                          capture_factory=lambda e, u: StaticCapture(JPEG))
    assert d2 is not None
    tr = d2._transport("U2")
    assert type(tr).__name__ == "WinCenterHidTransport" and tr.base_url == "http://127.0.0.1:9999"
    assert d2.list_devices()[0].meta["control"] == "wincenter"


def test_build_passes_control_pointer_meta(tmp_path):
    cfg = _cfg(tmp_path)
    d = build_hid_driver(cfg, raw=json.dumps({
        "UDID-L": {"port": "/dev/x", "control": "otg", "pointer": {"mode": "absolute"}}}),
        transport_factory=lambda p: FakeTransport(),
        capture_factory=lambda e, u: StaticCapture(JPEG))
    assert d is not None
    meta = d.list_devices()[0].meta
    assert meta["control"] == "otg" and meta["pointer"] == "absolute"
