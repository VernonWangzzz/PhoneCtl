from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from phonectl.config import Config
from phonectl.device_groups import (
    GroupError,
    delete_group,
    group_members,
    load_store,
    set_alias,
    set_group,
)
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.server.app import create_app
from phonectl.service import AppState
from tests.conftest import FakeDriver

TOKEN = "test-token"


def H():
    return {"X-PhoneCtl-Token": TOKEN}


@pytest.fixture
def env(tmp_path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path, token=TOKEN)
    cfg.ensure_dirs()
    st = AppState(cfg, pool=DevicePool([FakeDriver()]), chain=PerceiveChain([TreePerceiver()]))
    st.refresh_devices()
    app = create_app(st, TOKEN)
    return {"client": TestClient(app), "state": st, "driver": st.pool.driver_for("fake-1")}


def test_store_alias_and_groups(tmp_path):
    set_alias(tmp_path, "dev-1", "  一号机 ")
    store = load_store(tmp_path)
    assert store["aliases"] == {"dev-1": "一号机"}
    set_alias(tmp_path, "dev-1", "")
    assert load_store(tmp_path)["aliases"] == {}
    with pytest.raises(GroupError):
        set_alias(tmp_path, "dev-1", "x" * 41)

    set_group(tmp_path, "工作机", ["dev-1", "dev-2", "dev-1"])
    assert group_members(tmp_path, "工作机") == ["dev-1", "dev-2"]
    set_group(tmp_path, "工作机", ["dev-3"], append=True)
    assert group_members(tmp_path, "工作机") == ["dev-1", "dev-2", "dev-3"]
    set_group(tmp_path, "工作机", ["dev-9"])  # 非 append 覆盖
    assert group_members(tmp_path, "工作机") == ["dev-9"]
    for bad in ("../x", "a b", "", "x" * 33):
        with pytest.raises(GroupError):
            set_group(tmp_path, bad, ["dev-1"])
    assert delete_group(tmp_path, "工作机") is True
    assert delete_group(tmp_path, "工作机") is False
    assert group_members(tmp_path, "工作机") is None


def test_api_alias_groups_and_group_action_uses_saved_group(env):
    c = env["client"]
    r = c.put("/devices/fake-1/alias", headers=H(), json={"alias": "测试机"})
    assert r.status_code == 200 and r.json()["alias"] == "测试机"
    devs = c.get("/devices", headers=H()).json()
    assert devs[0]["alias"] == "测试机"
    assert c.put("/devices/fake-1/alias", headers=H(), json={"alias": "x" * 81}).status_code == 422

    g = c.put("/groups/work", headers=H(), json={"device_ids": ["fake-1"]})
    assert g.status_code == 200 and g.json()["device_ids"] == ["fake-1"]
    listed = c.get("/groups", headers=H()).json()
    assert listed["groups"]["work"] == ["fake-1"] and listed["aliases"]["fake-1"] == "测试机"

    # 分组动作不传 device_ids → 使用保存的分组成员
    res = c.post("/groups/work/actions", headers=H(),
                 json={"device_ids": [], "action": "tap", "params": {"x": 0.5, "y": 0.5, "norm": True}})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] == 1 and len(env["driver"].taps) == 1
    # 未知分组且无 device_ids → 400
    assert c.post("/groups/nope/actions", headers=H(),
                  json={"device_ids": [], "action": "tap", "params": {}}).status_code == 400
    # 分组非法名
    assert c.put("/groups/bad%20name", headers=H(), json={"device_ids": ["fake-1"]}).status_code == 400
    # 删除别名与分组
    assert c.delete("/devices/fake-1/alias", headers=H()).json()["alias"] == ""
    assert "alias" not in c.get("/devices", headers=H()).json()[0]
    assert c.delete("/groups/work", headers=H()).json()["ok"] is True
    assert c.delete("/groups/work", headers=H()).status_code == 404
