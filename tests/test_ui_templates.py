from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from phonectl.config import Config
from phonectl.devices.pool import DevicePool
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from phonectl.server.app import create_app
from phonectl.service import AppState
from phonectl.ui_templates import (
    UiTemplate,
    UiTemplateError,
    delete_template,
    list_templates,
    load_template,
    save_template,
)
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
    return {"client": TestClient(app), "state": st, "app": app}


def test_save_load_list_delete(tmp_path: Path):
    tpl = save_template(tmp_path, UiTemplate(id="login-v1", name="登录框", html="<button>ok</button>",
                                            css="button{color:red}", js="console.log(1)", width=600, height=500))
    assert tpl.updated_at > 0
    got = load_template(tmp_path, "login-v1")
    assert got.name == "登录框" and got.html == "<button>ok</button>" and got.css == "button{color:red}"
    assert got.js == "console.log(1)" and got.width == 600 and got.height == 500
    items = list_templates(tmp_path)
    assert [i["id"] for i in items] == ["login-v1"]
    assert items[0]["name"] == "登录框"
    assert delete_template(tmp_path, "login-v1") is True
    assert delete_template(tmp_path, "login-v1") is False
    assert list_templates(tmp_path) == []
    with pytest.raises(KeyError):
        load_template(tmp_path, "missing")


def test_invalid_id_rejected_and_no_path_traversal(tmp_path: Path):
    for bad in ("../evil", "a/b", "", ".hidden", "x" * 65, "中文"):
        with pytest.raises(UiTemplateError):
            save_template(tmp_path, UiTemplate(id=bad, name="x", html=""))
    # 往返正常 id
    save_template(tmp_path, UiTemplate(id="a_b-1", name="x", html="<p>hi</p>"))
    assert load_template(tmp_path, "a_b-1").html == "<p>hi</p>"


def test_api_crud(env):
    c = env["client"]
    headers = H()
    res = c.post("/ui-templates", headers=headers, json={
        "name": "确认弹窗", "html": "<div id='ok'>OK</div>", "css": "div{color:#fff}",
        "js": "document.addEventListener('click',()=>{})", "width": 640, "height": 420})
    assert res.status_code == 200
    tid = res.json()["id"]
    assert tid.startswith("tpl-")
    assert c.get("/ui-templates", headers=headers).json()["templates"][0]["id"] == tid
    got = c.get(f"/ui-templates/{tid}", headers=headers).json()
    assert got["html"] == "<div id='ok'>OK</div>" and got["width"] == 640
    bad = c.post("/ui-templates", headers=headers, json={"id": "../x", "name": "bad", "html": ""})
    assert bad.status_code == 400
    assert c.delete(f"/ui-templates/{tid}", headers=headers).json()["ok"] is True
    assert c.get(f"/ui-templates/{tid}", headers=headers).status_code == 404
    assert c.delete(f"/ui-templates/{tid}", headers=headers).status_code == 404


def test_designer_page_and_web_assets(env):
    c = env["client"]
    r = c.get("/designer")
    assert r.status_code == 200
    assert "GrapesJS" in r.text or "grapesjs" in r.text.lower()
    js = c.get("/web/vendor/grapesjs/grapes.min.js")
    assert js.status_code == 200 and len(js.content) > 100000
    bad = c.get("/web/../phonectl/config.py")
    assert bad.status_code == 404
