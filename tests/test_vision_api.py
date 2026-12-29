from __future__ import annotations

import base64
import io

from fastapi.testclient import TestClient
from PIL import Image

from services.vision.ocr_onnx.app import create_app


def png_b64() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (32, 16), (255, 255, 255)).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


class FakeEngine:
    name = "fake"

    def available(self):
        return True

    def recognize(self, image_bytes, *, lang="ch", roi=None):
        assert image_bytes.startswith(b"\x89PNG")
        return [{"text": "通用", "box": [[1, 2], [9, 2], [9, 8], [1, 8]], "confidence": 0.93}]


class DownEngine(FakeEngine):
    def available(self):
        return False


def test_vision_ocr_health_and_ocr():
    c = TestClient(create_app(FakeEngine()))
    assert c.get("/health").json() == {"ok": True, "engine": "fake", "available": True}
    r = c.post("/ocr", json={"image_b64": png_b64(), "lang": "ch"})
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True and data["engine"] == "fake"
    assert data["blocks"][0]["text"] == "通用"
    assert data["blocks"][0]["confidence"] == 0.93


def test_vision_ocr_validation_and_unavailable():
    c = TestClient(create_app(FakeEngine()))
    assert c.post("/ocr", json={}).status_code == 422
    assert c.post("/ocr", json={"image_b64": "!!!notbase64"}).status_code == 400
    assert c.post("/ocr", json={"image_url": "http://x/y.png"}).status_code == 501
    down = TestClient(create_app(DownEngine()))
    assert down.get("/health").json()["available"] is False
    assert down.post("/ocr", json={"image_b64": png_b64()}).status_code == 503


def test_vision_ocr_default_backend_fail_closed_if_no_rapidocr():
    from services.vision.ocr_onnx.app import RapidOCRBackend

    c = TestClient(create_app())
    h = c.get("/health").json()
    assert h["engine"] == "rapidocr"
    if not RapidOCRBackend().available():
        assert c.post("/ocr", json={"image_b64": png_b64()}).status_code == 503
