from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(not (shutil.which("javac") and shutil.which("java")), reason="需要 JDK 17+")
def test_java_sdk_compiles_and_passes_mock_suite(tmp_path: Path):
    src = [str(p) for p in (ROOT / "sdk" / "java" / "src").rglob("*.java")]
    test = [str(p) for p in (ROOT / "sdk" / "java" / "test").rglob("*.java")]
    classes = tmp_path / "classes"
    classes.mkdir()
    c = subprocess.run(["javac", "-d", str(classes), *src, *test], capture_output=True, text=True, timeout=60)
    assert c.returncode == 0, c.stderr
    r = subprocess.run(["java", "-cp", str(classes), "io.phonectl.TestSdk"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert "java sdk ok:" in r.stdout
    assert "health/devices/observe/screenshot/tap/runFlow/waitRun/report/agents/script/uiTemplates/error" in r.stdout


def test_java_sdk_files_and_readme():
    for p in ("Json.java", "PhoneCtlError.java", "PhoneCtlClient.java"):
        assert (ROOT / "sdk" / "java" / "src" / "io" / "phonectl" / p).is_file()
    readme = (ROOT / "sdk" / "java" / "README.md").read_text(encoding="utf-8")
    assert "PhoneCtlClient" in readme and "javac" in readme and "callAgent" in readme
