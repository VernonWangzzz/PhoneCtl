from __future__ import annotations

from phonectl.devices.drivers.wda import _parse_devicectl


def dev(udid, tunnel, transport, pairing="paired", reality="physical", name="iPhone"):
    return {
        "hardwareProperties": {"udid": udid, "reality": reality},
        "connectionProperties": {"tunnelState": tunnel, "transportType": transport,
                                 "pairingState": pairing},
        "deviceProperties": {"name": name},
    }


def test_physically_attached_disconnected_tunnel_is_ready():
    data = {"result": {"devices": [
        dev("u1", "connected", "wired"),
        dev("u2", "disconnected", "wired", "paired", name="USB idle"),
        dev("u3", "unavailable", None, name="Gone"),
        dev("u4", "connected", "wired", reality="simulated", name="Simulator"),
        dev("u5", "disconnected", "wired", pairing="unpaired", name="Unpaired"),
    ]}}
    out = {d.id: d for d in _parse_devicectl(data)}
    assert set(out) == {"u1", "u2"}
    assert out["u2"].name == "USB idle" and out["u2"].state == "ready"
    assert out["u2"].meta["tunnel"] == "disconnected"


def test_empty_or_malformed():
    assert _parse_devicectl({}) == []
    assert _parse_devicectl({"result": {"devices": [{"hardwareProperties": {}}]}}) == []
