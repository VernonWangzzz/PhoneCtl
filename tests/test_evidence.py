from __future__ import annotations

import json

from phonectl.evidence.diff import diff_runs, render_diff_markdown
from phonectl.evidence.session import EvidenceSession, load_run
from phonectl.flows.recorder import Recorder


def test_session_writes_and_loads(tmp_path):
    s = EvidenceSession(tmp_path / "r1", meta={"run_id": "r1", "flow": "t", "device_id": "d1"})
    shot = s.save_shot(b"\x89PNG\r\n\x1a\nfake", "observe")
    s.capture("tap Menu", op="tap", detail="ok", locate={"source": "tree", "confidence": 1.0},
              screenshot=shot)
    s.capture("expect x", op="expect", verdict="FAIL", detail="not found")
    s.finalize(False)
    doc = load_run(tmp_path / "r1")
    assert doc["meta"]["ok"] is False and len(doc["entries"]) == 2
    assert (tmp_path / "r1" / "shots" / "01-observe.png").exists()
    md = (tmp_path / "r1" / "report.md").read_text()
    assert "失败步骤" in md and "#2" in md


def test_diff_runs():
    a = {"meta": {"run_id": "a"}, "entries": [
        {"index": 1, "op": "tap", "label": "Menu", "verdict": "ok", "locate": {"source": "tree"}},
        {"index": 2, "op": "observe", "label": "页", "verdict": "ok"},
    ]}
    b = {"meta": {"run_id": "b"}, "entries": [
        {"index": 1, "op": "tap", "label": "Menu", "verdict": "FAIL", "locate": {"source": "ocr"}},
        {"index": 3, "op": "expect", "label": "x", "verdict": "ok"},
    ]}
    r = diff_runs(a, b)
    assert r["a"]["steps"] == 2 and r["b"]["steps"] == 2
    assert len(r["only_a"]) == 1 and len(r["only_b"]) == 1 and len(r["changed"]) == 1
    md = render_diff_markdown(r)
    assert "run diff" in md and "verdict" in md


def test_recorder_builds_flow():
    rec = Recorder()
    rec.record("tap", label="Menu")  # not active → ignored
    rec.start()
    rec.record("launch", bundle="com.x")
    rec.record("tap", label="Menu")
    rec.record("tap", x=22.4, y=84.2)
    rec.record("type", text="Latte")
    rec.record("observe")
    rec.stop()
    flow = rec.to_flow("demo")
    assert flow["steps"] == [
        {"op": "launch com.x"}, {"op": "tap Menu"}, {"op": "tapxy 22 84"},
        {"op": "type Latte"}, {"op": "observe"},
    ]
