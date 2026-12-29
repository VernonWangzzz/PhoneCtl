from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from phonectl.cli import main as cli_main
from services.market.app import create_app
from services.market.store import MarketError, MarketStore

SCRIPT = "console.log('market script'); params.a * 2"


def test_market_store_lifecycle_versions_and_downloads(tmp_path: Path):
    st = MarketStore(tmp_path / "market.db")
    item = st.create_listing("蓝牙助手", SCRIPT, description="搜索蓝牙", category="script",
                             version="1.0.0", filename="bt.js", author="tester", price_cents=0)
    lid = item["id"]
    assert lid.startswith("l_") and item["status"] == "pending"
    assert item["sha256"] == st._sha(SCRIPT) and item["downloads"] == 0
    assert len(item["versions"]) == 1 and item["versions"][0]["version"] == "1.0.0"
    # 未审核不可下载
    with pytest.raises(MarketError) as e:
        st.download(lid)
    assert e.value.code == "not_approved"
    # 拒绝 → 不可下载；再次审核报 not_pending
    rej = st.review(lid, "reject", reason="需补充说明", reviewer="rev1")
    assert rej["status"] == "rejected" and rej["reject_reason"] == "需补充说明"
    with pytest.raises(MarketError) as e2:
        st.review(lid, "approve")
    assert e2.value.code == "not_pending"
    # 发布新版本 → 回到 pending，版本历史 +1，且版本号唯一
    v2 = st.add_version(lid, SCRIPT + "\n// v2", "1.1.0", changelog="fix")
    assert v2["status"] == "pending" and v2["version"] == "1.1.0" and v2["reject_reason"] == ""
    assert [v["version"] for v in v2["versions"]] == ["1.0.0", "1.1.0"]
    with pytest.raises(MarketError) as e3:
        st.add_version(lid, SCRIPT, "1.1.0")
    assert e3.value.code == "duplicate_version"
    # 审核通过 → 可下载、计数、下载记录
    appr = st.review(lid, "approve", reviewer="rev2")
    assert appr["status"] == "approved" and appr["reviewed_by"] == "rev2"
    got = st.download(lid, actor="u1")
    assert got["content"] == v2["content"] and got["downloads"] == 1
    got2 = st.download(lid, actor="u2")
    assert got2["downloads"] == 2
    # 列表/搜索/过滤/统计
    st.create_listing("Second Script", "true;", category="flow", version="0.1.0")
    res = st.list_listings(status="approved")
    assert res["total"] == 1 and res["listings"][0]["id"] == lid
    assert "content" not in res["listings"][0]
    assert st.list_listings(q="蓝牙")["total"] == 1
    assert st.list_listings(category="flow")["total"] == 1
    stats = st.stats()
    assert stats["total"] == 2 and stats["by_status"]["approved"] == 1 and stats["downloads"] == 2
    # 删除
    assert st.delete_listing(lid) is True and st.get_listing(lid) is None
    assert st.delete_listing(lid) is False


def test_market_store_validation(tmp_path: Path):
    st = MarketStore(tmp_path / "market.db")
    with pytest.raises(MarketError) as e:
        st.create_listing("", SCRIPT)
    assert e.value.code == "bad_name"
    with pytest.raises(MarketError) as e2:
        st.create_listing("ok", SCRIPT, version="bad version!")
    assert e2.value.code == "bad_version"
    with pytest.raises(MarketError) as e3:
        st.create_listing("ok", "   ")
    assert e3.value.code == "empty_content"
    with pytest.raises(MarketError) as e4:
        st.create_listing("ok", "x" * (256 * 1024 + 1))
    assert e4.value.code == "content_too_large"
    with pytest.raises(MarketError) as e5:
        st.create_listing("ok", SCRIPT, filename="../evil.js")
    assert e5.value.code == "bad_filename"
    with pytest.raises(MarketError) as e6:
        st.review("l_nope", "approve")
    assert e6.value.code == "not_found"


def test_market_http_admin_public_and_fail_closed(tmp_path: Path):
    app = create_app(admin_token="madm", db_path=str(tmp_path / "market.db"))
    c = TestClient(app)
    h = {"X-Market-Admin-Token": "madm"}
    assert c.get("/health").json()["admin_ready"] is True
    # 管理端鉴权
    assert c.get("/listings").status_code == 401
    assert c.get("/listings", headers={"X-Market-Admin-Token": "bad"}).status_code == 401
    # 上传
    r = c.post("/listings", headers=h, json={"name": "OCR 示例", "content": SCRIPT, "version": "1.0.0",
                                             "description": "演示", "author": "ada"})
    assert r.status_code == 200
    lid = r.json()["listing"]["id"]
    assert r.json()["listing"]["status"] == "pending"
    # 公开市场不显示 pending，下载 403
    assert c.get("/market/listings").json()["total"] == 0
    assert c.get(f"/market/listings/{lid}").status_code == 404
    dr = c.get(f"/market/listings/{lid}/download")
    assert dr.status_code == 403 and "not_approved" in dr.json()["detail"]
    # 审核通过
    rv = c.post(f"/listings/{lid}/review", headers=h, json={"action": "approve", "reviewer": "rev"})
    assert rv.status_code == 200 and rv.json()["listing"]["status"] == "approved"
    pub = c.get("/market/listings").json()
    assert pub["total"] == 1 and pub["listings"][0]["id"] == lid
    detail = c.get(f"/market/listings/{lid}").json()["listing"]
    assert "content" not in detail and len(detail["versions"]) == 1
    dl = c.get(f"/market/listings/{lid}/download", params={"actor": "web"})
    assert dl.status_code == 200 and dl.text == SCRIPT
    assert dl.headers["x-script-sha256"] == r.json()["listing"]["sha256"]
    assert dl.headers["x-listing-version"] == "1.0.0"
    assert c.get("/listings", headers=h).json()["stats"]["downloads"] == 1
    # 新版本 → 重新 pending；旧版本仍在历史
    v = c.post(f"/listings/{lid}/versions", headers=h, json={"version": "1.1.0", "content": SCRIPT + "\n//v2",
                                                              "changelog": "v2"})
    assert v.status_code == 200 and v.json()["listing"]["status"] == "pending"
    assert c.get("/market/listings").json()["total"] == 0
    # 删除
    assert c.delete(f"/listings/{lid}", headers=h).status_code == 200
    assert c.delete(f"/listings/{lid}", headers=h).status_code == 404
    # 未配置管理 token 时管理端点 503 fail-closed
    app2 = create_app(admin_token="", db_path=str(tmp_path / "m2.db"))
    c2 = TestClient(app2)
    assert c2.get("/health").json()["admin_ready"] is False
    assert c2.get("/listings", headers=h).status_code == 503


def test_market_canary_rollback_http_and_cli(tmp_path: Path, capsys):
    app = create_app(admin_token="madm", db_path=str(tmp_path / "market.db"))
    c = TestClient(app)
    h = {"X-Market-Admin-Token": "madm"}
    v1 = SCRIPT
    v2 = SCRIPT + "\n// canary v2"
    lid = c.post("/listings", headers=h, json={"name": "灰度脚本", "content": v1, "version": "1.0.0"}).json()["listing"]["id"]
    # 稳定版 v1 审核通过
    assert c.post(f"/listings/{lid}/review", headers=h, json={"action": "approve"}).status_code == 200

    # 灰度候选：参数校验
    assert c.post(f"/listings/{lid}/canary", headers=h, json={"version": "1.0.0", "content": v2}).json()["detail"].startswith("same_as_stable")
    assert c.post(f"/listings/{lid}/canary", headers=h, json={"version": "1.1.0", "content": v2, "percent": 101}).status_code == 400
    assert c.post(f"/listings/{lid}/canary/review", headers=h, json={"action": "approve"}).status_code == 404  # no_canary
    # 设置灰度候选（pending 时不生效）
    cr = c.post(f"/listings/{lid}/canary", headers=h, json={"version": "1.1.0", "content": v2, "percent": 50, "changelog": "gray"})
    assert cr.status_code == 200 and cr.json()["listing"]["canary_version"] == "1.1.0"
    assert cr.json()["listing"]["canary_status"] == "pending"
    d0 = c.get(f"/market/listings/{lid}/download", params={"actor": "user-1"})
    assert d0.headers["x-listing-channel"] == "stable" and d0.text == v1
    # 未通过审核的灰度版本不能提升
    pr0 = c.post(f"/listings/{lid}/canary/promote", headers=h)
    assert pr0.status_code == 409 and "canary_not_approved" in pr0.json()["detail"]
    # 审核通过 → 按 actor 分桶分流，且同 actor 稳定
    rv = c.post(f"/listings/{lid}/canary/review", headers=h, json={"action": "approve"})
    assert rv.status_code == 200 and rv.json()["listing"]["canary_status"] == "approved"
    buckets = {a: MarketStore.bucket(lid, a) for a in [f"u{i}" for i in range(40)]}
    canary_actors = [a for a, b in buckets.items() if b < 50]
    stable_actors = [a for a, b in buckets.items() if b >= 50]
    assert canary_actors and stable_actors
    for a in canary_actors[:5]:
        r1 = c.get(f"/market/listings/{lid}/download", params={"actor": a})
        r2 = c.get(f"/market/listings/{lid}/download", params={"actor": a})
        assert r1.headers["x-listing-channel"] == "canary" and r1.headers["x-listing-version"] == "1.1.0"
        assert r1.text == v2 and r2.text == v2
        assert r1.headers["x-script-sha256"] == MarketStore._sha(v2)
    ra = c.get(f"/market/listings/{lid}/download", params={"actor": stable_actors[0]})
    assert ra.headers["x-listing-channel"] == "stable" and ra.text == v1
    # 匿名（无 actor）不下发灰度
    anon = c.get(f"/market/listings/{lid}/download")
    assert anon.headers["x-listing-channel"] == "stable" and anon.text == v1
    # 调整灰度比例
    pc = c.post(f"/listings/{lid}/canary/percent", headers=h, json={"percent": 0})
    assert pc.status_code == 200
    assert c.get(f"/market/listings/{lid}/download", params={"actor": canary_actors[0]}).headers["x-listing-channel"] == "stable"
    assert c.post(f"/listings/{lid}/canary/percent", headers=h, json={"percent": 100}).status_code == 200
    assert c.get(f"/market/listings/{lid}/download", params={"actor": canary_actors[0]}).headers["x-listing-channel"] == "canary"
    # 公共详情不泄露 canary 内容/字段
    pub = c.get(f"/market/listings/{lid}").json()["listing"]
    assert "canary_content" not in pub and "canary_version" not in pub and "content" not in pub
    # 拒绝灰度 → 不再下发
    rej = c.post(f"/listings/{lid}/canary/review", headers=h, json={"action": "reject", "reason": "bug"})
    assert rej.status_code == 409  # 已 approved 不可再审（not_pending）
    # 重新设置新的候选
    c.post(f"/listings/{lid}/canary", headers=h, json={"version": "1.2.0", "content": v2 + "", "percent": 100})
    c.post(f"/listings/{lid}/canary/review", headers=h, json={"action": "approve"})
    # 提升为稳定版本
    pr = c.post(f"/listings/{lid}/canary/promote", headers=h).json()["listing"]
    assert pr["version"] == "1.2.0" and pr["status"] == "approved" and pr["canary_version"] == ""
    assert [x["version"] for x in pr["versions"]] == ["1.0.0", "1.2.0"]
    dl = c.get(f"/market/listings/{lid}/download", params={"actor": "anyone"})
    assert dl.headers["x-listing-version"] == "1.2.0" and dl.headers["x-listing-channel"] == "stable"
    # 回滚（默认回到上一个历史版本 1.0.0）
    rb = c.post(f"/listings/{lid}/rollback", headers=h).json()["listing"]
    assert rb["version"] == "1.0.0" and rb["status"] == "approved" and rb["reviewed_by"] == "rollback"
    assert c.get(f"/market/listings/{lid}/download", params={"actor": "x"}).text == v1
    # 回滚到指定版本 + 错误分支
    rb2 = c.post(f"/listings/{lid}/rollback", headers=h, json={"version": "1.2.0"}).json()["listing"]
    assert rb2["version"] == "1.2.0"
    assert c.post(f"/listings/{lid}/rollback", headers=h, json={"version": "9.9.9"}).status_code == 400
    # 单版本 listing 无历史可回滚
    lid2 = c.post("/listings", headers=h, json={"name": "单版本", "content": "x=1;", "version": "0.1.0"}).json()["listing"]["id"]
    r_np = c.post(f"/listings/{lid2}/rollback", headers=h)
    assert r_np.status_code == 409 and "no_previous_version" in r_np.json()["detail"]
    # abort canary 清空候选
    c.post(f"/listings/{lid}/canary", headers=h, json={"version": "2.0.0", "content": "y=2;", "percent": 30})
    ab = c.post(f"/listings/{lid}/canary/abort", headers=h).json()["listing"]
    assert ab["canary_version"] == "" and ab["canary_percent"] == 0
    assert c.post(f"/listings/{lid}/canary/promote", headers=h).status_code == 404  # no_canary
    # 鉴权：灰度/回滚端点同样要求管理 token
    assert c.post(f"/listings/{lid}/rollback").status_code == 401
    assert c.post(f"/listings/{lid}/canary", json={"version": "3.0.0", "content": "z=3;"}).status_code == 401

    # CLI：upload → approve → canary → canary-review approve → 分桶下载 → promote → rollback
    dbf = tmp_path / "cli-gray.db"
    f1 = tmp_path / "g1.js"; f1.write_text("console.log(1)", encoding="utf-8")
    f2 = tmp_path / "g2.js"; f2.write_text("console.log(2)", encoding="utf-8")
    assert cli_main(["market", "upload", "--db", str(dbf), "--file", str(f1), "--name", "CLI灰度", "--version", "1.0.0"]) == 0
    cid = json.loads(capsys.readouterr().out)["id"]
    assert cli_main(["market", "review", cid, "--db", str(dbf), "--review-action", "approve"]) == 0
    capsys.readouterr()
    assert cli_main(["market", "canary", cid, "--db", str(dbf), "--file", str(f2), "--version", "1.1.0", "--percent", "100"]) == 0
    st_json = json.loads(capsys.readouterr().out)
    assert st_json["canary_version"] == "1.1.0" and st_json["canary_percent"] == 100
    assert cli_main(["market", "canary-review", cid, "--db", str(dbf), "--review-action", "approve"]) == 0
    capsys.readouterr()
    out = tmp_path / "dl-gray.js"
    assert cli_main(["market", "download", cid, "--db", str(dbf), "--actor", "cli-gray", "--out", str(out)]) == 0
    meta = json.loads(capsys.readouterr().out)
    assert meta["version"] == "1.1.0" and meta["channel"] == "canary" and out.read_text(encoding="utf-8") == "console.log(2)"
    assert cli_main(["market", "canary-promote", cid, "--db", str(dbf)]) == 0
    assert json.loads(capsys.readouterr().out)["version"] == "1.1.0"
    assert cli_main(["market", "rollback", cid, "--db", str(dbf), "--version", "1.0.0"]) == 0
    assert json.loads(capsys.readouterr().out)["version"] == "1.0.0"


def test_market_old_db_migration_adds_canary_columns(tmp_path: Path):
    import sqlite3

    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE listings (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
          category TEXT NOT NULL DEFAULT 'script', version TEXT NOT NULL, content TEXT NOT NULL,
          filename TEXT NOT NULL DEFAULT 'main.js', lang TEXT NOT NULL DEFAULT 'javascript',
          sha256 TEXT NOT NULL, price_cents INTEGER NOT NULL DEFAULT 0, author TEXT NOT NULL DEFAULT '',
          status TEXT NOT NULL DEFAULT 'pending', reject_reason TEXT NOT NULL DEFAULT '',
          downloads INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL,
          reviewed_by TEXT NOT NULL DEFAULT '', reviewed_at REAL
        );
        """)
    conn.execute("INSERT INTO listings(id,name,version,content,sha256,created_at,updated_at,status) "
                 "VALUES('l_old','旧条目','1.0.0','x=1;','abc',1.0,1.0,'approved')")
    conn.commit(); conn.close()
    st = MarketStore(db)
    item = st.get_listing("l_old")
    assert item is not None and item["canary_version"] == "" and item["canary_percent"] == 0
    got = st.download("l_old", actor="a")
    assert got["channel"] == "stable" and got["content"] == "x=1;"
    # 旧库也能设置灰度
    st.set_canary("l_old", "x=2;", "1.1.0", percent=100)
    st.review_canary("l_old", "approve")
    assert st.download("l_old", actor="a")["channel"] == "canary"


def test_market_cli_upload_review_download(tmp_path: Path, monkeypatch, capsys):
    db = tmp_path / "cli-market.db"
    f = tmp_path / "script.js"
    f.write_text(SCRIPT, encoding="utf-8")
    assert cli_main(["market", "upload", "--db", str(db), "--file", str(f), "--name", "CLI 脚本",
                     "--version", "2.0.0", "--category", "script", "--author", "cli"]) == 0
    item = json.loads(capsys.readouterr().out)
    lid = item["id"]
    assert item["status"] == "pending" and item["version"] == "2.0.0"
    # 下载未审核 → 非 0
    assert cli_main(["market", "download", lid, "--db", str(db)]) == 1
    assert "not_approved" in capsys.readouterr().err
    # 审核通过 + 下载到文件
    assert cli_main(["market", "review", lid, "--db", str(db), "--review-action", "approve", "--reviewer", "me"]) == 0
    r = json.loads(capsys.readouterr().out)
    assert r["status"] == "approved"
    out = tmp_path / "dl.js"
    assert cli_main(["market", "download", lid, "--db", str(db), "--out", str(out)]) == 0
    meta = json.loads(capsys.readouterr().out)
    assert out.read_text(encoding="utf-8") == SCRIPT and meta["downloads"] == 1
    assert cli_main(["market", "list", "--db", str(db), "--status", "approved"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["total"] == 1 and listed["listings"][0]["id"] == lid
    assert cli_main(["market", "stats", "--db", str(db)]) == 0
    assert json.loads(capsys.readouterr().out)["total"] == 1
