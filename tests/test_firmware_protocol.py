"""tests/test_firmware_protocol.py — host 编译运行固件协议 C++ 单测（无硬件）。"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / "firmware" / "esp32-hid" / "host_test"


def _compile_and_run(tmp_path, src_name, expect_text):
    compiler = shutil.which("c++") or shutil.which("clang++") or shutil.which("g++")
    if not compiler:
        pytest.skip("没有 C++ 编译器（需要 c++/clang++/g++ 才能编译固件 host 测试）")
    out = tmp_path / src_name.replace(".cpp", "")
    src = HOST / src_name
    p = subprocess.run([compiler, "-std=c++11", "-Wall", "-Wextra", "-o", str(out), str(src)],
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, f"compile failed:\n{p.stderr[:2000]}"
    r = subprocess.run([str(out)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert expect_text in r.stdout


def test_firmware_protocol_host_compile_and_run(tmp_path):
    _compile_and_run(tmp_path, "test_protocol.cpp", "hid_protocol host tests ok")


def test_firmware_device_host_compile_and_run(tmp_path):
    _compile_and_run(tmp_path, "test_device.cpp", "hid_device host tests ok")


@pytest.mark.parametrize("rel", [
    "firmware/esp32-hid/ble/src/ble_backend.cpp",
    "firmware/esp32-hid/otg/src/otg_backend.cpp",
])
def test_firmware_backend_stubs_host_syntax(rel):
    compiler = shutil.which("c++") or shutil.which("clang++") or shutil.which("g++")
    if not compiler:
        pytest.skip("没有 C++ 编译器")
    src = ROOT / rel
    p = subprocess.run([compiler, "-std=c++11", "-Wall", "-Wextra", "-fsyntax-only", str(src)],
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr[:2000]
