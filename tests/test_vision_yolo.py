from __future__ import annotations

import base64
import io
import os
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from services.vision.app import create_app
from services.vision.yolo_onnx import COCO_NAMES, YoloxOnnxDetector, decode_yolox, letterbox


def b64_png(img: Image.Image) -> str:
    b = io.BytesIO()
    img.save(b, format="PNG")
    return base64.b64encode(b.getvalue()).decode()


class FakeDet:
    model_path = "/tmp/fake.onnx"

    def available(self):
        return True

    def detect(self, bgr, *, threshold=0.3, nms=0.45):
        return {"objects": [{"label": "cell phone", "score": 0.91, "box": [10, 20, 110, 220],
                             "nx": 60 / 400, "ny": 120 / 300}],
                "count": 1, "took_ms": 5, "input_hw": [416, 416]}


class DownDet:
    model_path = ""

    def available(self):
        return False


def test_decode_yolox_synthetic_grid():
    raw = np.zeros((1, 3549, 85), dtype=np.float32)
    # 第一个 anchor 属于 stride 8 / 网格 (0,0)：cx=cy=0,w=h=0 → 解码中心 (0,0)、宽高 8
    raw[0, 0, 4] = 0.9
    raw[0, 0, 5] = 0.8  # class 0 person
    # 最后一个 anchor 属于 stride 32 最后网格（12,12）：偏移 0 → 中心 (384,384)，宽高 32
    raw[0, -1, 4] = 0.8
    raw[0, -1, 5 + 16] = 0.9  # class 16 dog
    out = decode_yolox(raw, (416, 416))[0]
    assert out[0, 0] == pytest.approx(0.0) and out[0, 1] == pytest.approx(0.0)
    assert out[0, 2] == pytest.approx(8.0) and out[0, 3] == pytest.approx(8.0)
    assert out[-1, 0] == pytest.approx(384.0) and out[-1, 1] == pytest.approx(384.0)
    assert out[-1, 2] == pytest.approx(32.0) and out[-1, 3] == pytest.approx(32.0)


def test_letterbox_ratio_and_padding():
    img = np.zeros((576, 768, 3), dtype=np.uint8)
    chw, ratio = letterbox(img, (416, 416))
    assert ratio == pytest.approx(416 / 768)
    assert chw.shape == (1, 3, 416, 416) and chw.dtype == np.float32
    # 缩放到 416x312，下方 104 行为灰边 114；上方为黑 0
    assert chw[0, 0, 0, 0] == 0 and chw[0, 0, 415, 0] == 114


def test_detect_fail_closed_and_fake_detector(monkeypatch):
    monkeypatch.delenv("PHONECTL_YOLO_MODEL", raising=False)
    c = TestClient(create_app(detector=DownDet()))
    img = Image.new("RGB", (32, 32), "white")
    r = c.post("/vision/detect", json={"image_b64": b64_png(img)})
    assert r.status_code == 503 and "模型" in r.text
    h = c.get("/health").json()
    assert h["detect"]["available"] is False and h["detect"]["engine"] == "yolox-onnx"

    c2 = TestClient(create_app(detector=FakeDet()))
    r2 = c2.post("/vision/detect", json={"image_b64": b64_png(img), "threshold": 0.5})
    assert r2.status_code == 200
    j = r2.json()
    assert j["ok"] is True and j["engine"] == "yolox-onnx" and j["model"] == "fake.onnx"
    assert j["objects"][0]["label"] == "cell phone" and j["count"] == 1
    assert c2.post("/vision/detect", json={"image_b64": "!!!"}).status_code == 400


def test_yolo_labels_and_availability(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("PHONECTL_YOLO_MODEL", raising=False)
    d = YoloxOnnxDetector()
    assert d.available() is False and len(COCO_NAMES) == 80 and COCO_NAMES[0] == "person"
    d2 = YoloxOnnxDetector(model_path=str(tmp_path / "nope.onnx"))
    assert d2.available() is False
    p = tmp_path / "m.onnx"
    p.write_bytes(b"x")
    assert YoloxOnnxDetector(model_path=str(p)).available() is True


@pytest.mark.skipif(not os.environ.get("PHONECTL_YOLO_MODEL") or not os.environ.get("PHONECTL_YOLO_TEST_IMG"),
                    reason="需要 PHONECTL_YOLO_MODEL 与 PHONECTL_YOLO_TEST_IMG")
def test_real_yolox_model_on_dog_image():
    import cv2
    from pathlib import Path as P

    det = YoloxOnnxDetector(os.environ["PHONECTL_YOLO_MODEL"])
    assert det.available()
    img = cv2.imread(P(os.environ["PHONECTL_YOLO_TEST_IMG"]).as_posix())
    out = det.detect(img, threshold=0.3)
    labels = {o["label"] for o in out["objects"]}
    assert "bicycle" in labels
    bike = max((o for o in out["objects"] if o["label"] == "bicycle"), key=lambda o: o["score"])
    assert bike["score"] >= 0.8 and bike["w"] > 100 and bike["h"] > 100
