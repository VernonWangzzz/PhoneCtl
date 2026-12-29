"""第三方许可合规：THIRD_PARTY_LICENSES.md 内容、随包许可文本、oss-choices 引用。"""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIC = ROOT / "THIRD_PARTY_LICENSES.md"

_spec = importlib.util.spec_from_file_location("build_app", ROOT / "packaging" / "desktop" / "build_app.py")
assert _spec and _spec.loader
build_app_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_app_mod)


def test_third_party_licenses_covers_bundled_and_repo_assets():
    assert LIC.is_file()
    t = LIC.read_text(encoding="utf-8")
    # 随包内置二进制
    assert "adb" in t and "Apache-2.0" in t and "NOTICE.txt" in t and "platform-tools" in t
    assert "ffmpeg" in t and "LGPL-2.1-or-later" in t and "--disable-nonfree" in t
    assert "ffmpeg.org/releases/ffmpeg-7.1.tar.xz" in t and "tools/build-ffmpeg-macos.sh" in t
    assert "scrcpy-server" in t and "v5.1" in t
    # PyInstaller bootloader 例外 + Electron 壳（MIT/Chromium）
    assert "PyInstaller" in t and "bootloader" in t and "GPL-2.0-or-later" in t and "例外" in t
    assert "Electron" in t and "MIT" in t and "Chromium" in t and "LICENSE.electron.txt" in t
    # Node.js 随包（host-js / Agent 会话页）
    assert "Node.js" in t and "nodejs.org/dist/v24.22.3" in t and "LICENSE.node.txt" in t
    assert "DeepSeek Harness" in t and "@deepseek-ai/dsh" in t and "DeepSeek-Harness-LICENSE.txt" in t
    # iPhone CoreDevice / WDA / 内置视觉（随包）
    assert "pymobiledevice3" in t and "GPL-3.0" in t
    assert "iPhone-use" in t and "iphone-use-LICENSE.txt" in t
    assert "RapidOCR" in t and "ONNX Runtime" in t and "YOLOX-Tiny" in t
    # 运行时内含
    assert "Pillow" in t or "pillow" in t
    assert "pyobjc" in t
    # 仓库内开源选型
    for kw in ("GrapesJS", "BSD-3-Clause", "RapidOCR", "PP-OCR", "YOLOX", "DeepSeek Harness", "MIT",
               "Rhino", "MPL-2.0", "go-ios", "OpenCV"):
        assert kw in t, kw
    # 不可再分发项明确登记
    assert "evermeet.cx" in t and "nonfree" in t
    # 随包路径说明
    assert "Contents/Resources/licenses/" in t or "Resources/licenses" in t


def test_docs_oss_choices_references_third_party_licenses():
    p = ROOT / "docs" / "oss-choices.md"
    t = p.read_text(encoding="utf-8")
    assert "THIRD_PARTY_LICENSES" in t
    # 新增的随包许可位置说明
    assert "Contents/Resources/licenses" in t or "licenses/" in t


def test_bundled_bin_license_files_exist_and_nonempty():
    bin_dir = ROOT / "third_party" / "bin" / build_app_mod.bin_platform()
    if not bin_dir.is_dir():
        return  # 二进制不入 git：未 fetch 的机器跳过
    notice = bin_dir / "NOTICE.txt"
    lgpl = bin_dir / "COPYING.LGPLv2.1"
    assert notice.is_file() and notice.stat().st_size > 1000
    assert "Android" in notice.read_text(encoding="utf-8", errors="replace")[:4000]
    assert lgpl.is_file() and "GNU LESSER GENERAL PUBLIC LICENSE" in lgpl.read_text(encoding="utf-8", errors="replace")


def test_copy_licenses_returns_names(tmp_path: Path):
    res = tmp_path / "Resources"
    res.mkdir()
    names = build_app_mod.copy_licenses(res, ROOT)
    assert "THIRD_PARTY_LICENSES.md" in names
    d = res / "licenses"
    assert (d / "THIRD_PARTY_LICENSES.md").is_file()
    bin_dir = ROOT / "third_party" / "bin" / build_app_mod.bin_platform()
    if bin_dir.is_dir():
        assert "NOTICE.txt" in names and "COPYING.LGPLv2.1" in names
        if (bin_dir / "LICENSE.node.txt").is_file():
            assert "LICENSE.node.txt" in names
