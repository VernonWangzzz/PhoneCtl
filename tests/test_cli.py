import json

import pytest

import phonectl.cli as cli
from phonectl.config import Config
from tests.conftest import FakeDriver


@pytest.fixture
def fake_cli(monkeypatch, tmp_path):
    drv = FakeDriver()
    monkeypatch.setattr(cli, "build_driver", lambda cfg: drv)
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    monkeypatch.setattr(cli, "default_config", lambda: cfg)
    return drv


def test_devices(fake_cli, capsys):
    assert cli.main(["devices"]) == 0
    out = capsys.readouterr().out
    assert "fake-1" in out and "ready" in out


def test_observe_text(fake_cli, capsys):
    assert cli.main(["observe"]) == 0
    out = capsys.readouterr().out
    assert "Add To Cart" in out and "402x874" in out
    # --device 也可以写在子命令后面
    assert cli.main(["observe", "--device", "fake-1"]) == 0


def test_find_json(fake_cli, capsys):
    assert cli.main(["find", "Add To Cart"]) == 0
    out = capsys.readouterr().out
    assert '"source": "tree"' in out and '"confidence": 1.0' in out


def test_tap_text_uses_normalized_center(fake_cli, capsys):
    assert cli.main(["tap-text", "Add To Cart"]) == 0
    assert len(fake_cli.taps) == 1
    x, y, norm = fake_cli.taps[0]
    assert norm is True
    assert abs(x - 200 / 402) < 1e-3 and abs(y - 730 / 874) < 1e-3


def test_tap_text_does_not_tap_when_not_found(fake_cli, capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main(["tap-text", "nope-nope"])
    assert ei.value.code == 2
    assert fake_cli.taps == []


def write_flows(path):
    path.write_text(json.dumps({
        "demo": {"description": "示例", "variables": {"bundle": "com.x"},
                  "steps": ["launch {{bundle}}", "tap Menu", "observe"]},
    }, ensure_ascii=False))


def test_flows_list(fake_cli, tmp_path, capsys):
    p = tmp_path / "flows.json"
    write_flows(p)
    assert cli.main(["flows", "--flows", str(p)]) == 0
    out = capsys.readouterr().out
    assert "demo" in out and "tap Menu" in out


def test_parse_flow_map():
    assert cli._parse_flow_map("ios=ios-settings,android=android-home") == {
        "ios": "ios-settings", "android": "android-home"}
    assert cli._parse_flow_map("ios=a;android=b") == {"ios": "a", "android": "b"}
    assert cli._parse_flow_map(None) == {}
    with pytest.raises(SystemExit):
        cli._parse_flow_map("bad")


def test_run_and_diff(fake_cli, tmp_path, capsys):
    p = tmp_path / "flows.json"
    write_flows(p)
    assert cli.main(["run", "--flow", "demo", "--flows", str(p)]) == 0
    out = capsys.readouterr().out
    assert '"ok": true' in out and "report.md" in out
    runs = sorted((tmp_path / "runs").iterdir())
    assert len(runs) == 1
    # 再跑一次，diff 两次 run（步骤相同 → changed/only 均为空）
    assert cli.main(["run", "--flow", "demo", "--flows", str(p)]) == 0
    capsys.readouterr()
    runs = sorted((tmp_path / "runs").iterdir(), key=lambda x: x.stat().st_mtime_ns)
    assert cli.main(["diff", runs[0].name, runs[1].name]) == 0
    out = capsys.readouterr().out
    assert "run diff" in out and '"only_a": []' in out
