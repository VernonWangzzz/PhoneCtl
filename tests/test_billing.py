from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from services.billing.app import create_app
from services.billing.store import BillingError, BillingStore
from services.cloud.tenant_store import TenantStore

ADMIN = "bill-adm"
DAY = 86400.0


def test_billing_store_plans_cards_redeem_expiry_orders_ledger(tmp_path: Path):
    ts = TenantStore(tmp_path / "t.db")
    bs = BillingStore(tmp_path / "b.db")
    plans = {p["id"]: p for p in bs.list_plans()}
    assert {"starter", "pro", "team"} <= set(plans)
    assert plans["pro"]["price_cents"] == 9900 and plans["pro"]["days"] == 30
    with pytest.raises(BillingError) as e:
        bs.upsert_plan({"id": "bad", "remote_methods": ["nope"]})
    assert e.value.code == "bad_remote_methods"
    custom = bs.upsert_plan({"id": "custom", "name": "定制", "price_cents": 12300, "days": 7,
                             "max_devices": 2, "max_concurrency": 3, "max_tasks_per_day": 50,
                             "remote_methods": ["observe"]})
    assert bs.get_plan("custom")["remote_methods"] == ["observe"]

    t = ts.create_tenant("购物户")
    tid = t["id"]
    key = ts.create_key(tid)["key"]
    t0 = __import__("time").time()
    # 生成卡密：明文只返回一次，列表只有 tail/哈希前缀
    out = bs.generate_cards("pro", 2, days=10, batch="B1", now=t0)
    assert out["count"] == 2 and out["batch"] == "B1"
    codes = out["codes"]
    assert all(c.startswith("PC-") and len(c) == 17 for c in codes)
    cards = bs.list_cards(batch="B1")
    assert len(cards) == 2 and all(c["redeemed"] is False for c in cards)
    assert all("code" not in c and c["code_hash"].endswith("…") for c in cards)
    with pytest.raises(BillingError) as e:
        bs.generate_cards("nope", 1)
    assert e.value.code == "plan_not_found"
    with pytest.raises(BillingError):
        bs.generate_cards("pro", 0)

    # 兑换：写入租户套餐/配额/远程方法/到期；第二次拒绝
    r1 = bs.redeem_card(codes[0].lower(), tid, ts, now=t0)
    assert r1["ok"] is True and r1["days"] == 10
    ten = r1["tenant"]
    assert ten["plan"] == "pro" and ten["max_devices"] == 5 and ten["max_concurrency"] == 2
    assert ten["max_tasks_per_day"] == 5000 and ten["expires_at"] == pytest.approx(t0 + 10 * DAY)
    assert "run_flow" in ten["remote_methods"] and ten["expired"] is False
    again = bs.redeem_card(codes[0], tid, ts, now=t0)
    assert again["ok"] is False and again["code"] == "card_already_redeemed"
    missing = bs.redeem_card("PC-AAAA-BBBB-CCCC", tid, ts, now=t0)
    assert missing["code"] == "card_not_found"
    missing_t = bs.redeem_card(codes[1], "t_nope", ts, now=t0)
    assert missing_t["code"] == "tenant_not_found"
    # 续期：从当前到期时间累加
    out2 = bs.generate_cards("custom", 1, days=5, batch="B2", now=t0)
    r2 = bs.redeem_card(out2["codes"][0], tid, ts, now=t0 + DAY)
    assert r2["ok"] is True and r2["tenant"]["plan"] == "custom"
    assert r2["tenant"]["max_devices"] == 2 and r2["tenant"]["remote_methods"] == ["observe"]
    assert r2["tenant"]["expires_at"] == pytest.approx(t0 + 15 * DAY)
    # 过期卡密
    old = bs.generate_cards("pro", 1, batch="EXP", expires_at=t0 - 1, now=t0 - 100)
    rexp = bs.redeem_card(old["codes"][0], tid, ts, now=t0)
    assert rexp["ok"] is False and rexp["code"] == "card_expired"
    # 停用套餐
    bs.upsert_plan({"id": "off", "name": "停用套餐", "active": False})
    off = bs.generate_cards("off", 1, now=t0)
    roff = bs.redeem_card(off["codes"][0], tid, ts, now=t0)
    assert roff["ok"] is False and roff["code"] == "plan_unavailable"
    # 账本记录
    led = bs.list_ledger(tid)
    assert len(led) == 2 and {x["kind"] for x in led} == {"card_redeem"}
    assert led[0]["days"] in (5, 10) and led[0]["ref"].startswith("card:")

    # 到期后租户 key 失效 / 租约 expired；延长后恢复
    import time as _time

    rn = _time.time()
    ts.update_tenant(tid, expires_at=rn - 10)
    assert ts.verify_key(key) is None
    assert ts.acquire_lease(tid)["code"] == "expired"
    ts.update_tenant(tid, expires_at=rn + 100 * DAY)
    assert ts.verify_key(key) is not None

    # 订单：创建/支付/幂等/取消
    o1 = bs.create_order(tid, "pro", note="首单", now=t0)
    assert o1["status"] == "pending" and o1["amount_cents"] == 9900
    p1 = bs.pay_order(o1["order_id"], ts, external_ref="wx-1", now=t0)
    assert p1["ok"] is True and p1["kind"] == "order_paid" and p1["days"] == 30
    assert p1["order"]["status"] == "paid" and p1["order"]["external_ref"] == "wx-1"
    assert p1["tenant"]["plan"] == "pro"
    p1b = bs.pay_order(o1["order_id"], ts, now=t0)
    assert p1b["ok"] is True and p1b["kind"] == "order_already_paid"
    o2 = bs.create_order(tid, "team", amount_cents=1, now=t0)
    assert bs.cancel_order(o2["order_id"])["order"]["status"] == "cancelled"
    assert bs.pay_order(o2["order_id"], ts, now=t0)["code"] == "order_cancelled"
    assert bs.cancel_order(o1["order_id"])["code"] == "order_paid"
    assert bs.cancel_order("ord_nope")["code"] == "order_not_found"
    assert bs.pay_order("ord_nope", ts)["code"] == "order_not_found"
    assert len(bs.list_orders(tid)) == 2
    kinds = {x["kind"] for x in bs.list_ledger(tid)}
    assert "order_paid" in kinds
    # 退款：仅 paid 可退；写负金额账本；不可重复退/支付/取消
    o3 = bs.create_order(tid, "custom", now=t0)
    p3 = bs.pay_order(o3["order_id"], ts, now=t0)
    assert p3["ok"] is True
    rf = bs.refund_order(o3["order_id"], reason="用户申请", now=t0 + 1)
    assert rf["ok"] is True and rf["kind"] == "order_refunded" and rf["amount_cents"] == -12300
    assert rf["order"]["status"] == "refunded" and rf["order"]["refund_reason"] == "用户申请"
    assert rf["order"]["refunded_at"] == pytest.approx(t0 + 1)
    assert bs.refund_order(o3["order_id"])["code"] == "order_refunded"
    assert bs.pay_order(o3["order_id"], ts)["code"] == "order_refunded"
    assert bs.cancel_order(o3["order_id"])["code"] == "order_refunded"
    assert bs.refund_order(o1["order_id"])["ok"] is True
    # 失败回调：仅 pending → failed；不可支付/退款/取消
    o4 = bs.create_order(tid, "custom", now=t0)
    fo = bs.fail_order(o4["order_id"], reason="银行卡不足")
    assert fo["ok"] is True and fo["order"]["status"] == "failed"
    assert bs.pay_order(o4["order_id"], ts)["code"] == "order_failed"
    assert bs.refund_order(o4["order_id"])["code"] == "order_not_paid"
    assert bs.cancel_order(o4["order_id"])["code"] == "order_failed"
    refund_led = [x for x in bs.list_ledger(tid) if x["kind"] == "order_refunded"]
    assert len(refund_led) == 2 and refund_led[0]["amount_cents"] < 0
    ts.close()
    bs.close()


def test_billing_http_admin_and_tenant_flow(tmp_path: Path):
    ts = TenantStore(tmp_path / "ht.db")
    t = ts.create_tenant("HTTP户")
    tid = t["id"]
    key = ts.create_key(tid)["key"]
    # 无 admin token → 管理端 503
    c0 = TestClient(create_app(admin_token="", billing_db=str(tmp_path / "noadm.db"), tenant_store=ts))
    assert c0.post("/plans", json={"id": "x"}).status_code == 503
    app = create_app(admin_token=ADMIN, billing_db=str(tmp_path / "hb.db"), tenant_store=ts)
    c = TestClient(app)
    H = {"X-Billing-Admin-Token": ADMIN}
    assert c.get("/health").json()["admin_ready"] is True
    assert c.get("/plans").status_code == 200
    assert c.post("/plans", json={"id": "x"}).status_code == 401
    rp = c.post("/plans", headers=H, json={"id": "mini", "name": "迷你", "price_cents": 500, "days": 3,
                                           "max_devices": 2, "max_concurrency": 2, "max_tasks_per_day": 10,
                                           "remote_methods": ["observe"]})
    assert rp.status_code == 200 and rp.json()["plan"]["remote_methods"] == ["observe"]
    assert c.post("/plans", headers=H, json={"id": "bad", "remote_methods": ["zzz"]}).status_code == 400
    # 生成卡密
    rg = c.post("/cards/generate", headers=H, json={"plan_id": "mini", "count": 1, "days": 4, "batch": "HB"})
    assert rg.status_code == 200, rg.text
    code = rg.json()["codes"][0]
    assert c.get("/cards").status_code == 401
    cl = c.get("/cards", headers=H, params={"batch": "HB"}).json()["cards"]
    assert len(cl) == 1 and cl[0]["redeemed"] is False
    # 租户自助兑换
    assert c.post("/redeem", json={"code": code}).status_code == 401
    rdm = c.post("/redeem", headers={"X-API-Key": key}, json={"code": code})
    assert rdm.status_code == 200, rdm.text
    assert rdm.json()["tenant"]["plan"] == "mini" and rdm.json()["days"] == 4
    assert c.post("/redeem", headers={"X-API-Key": key}, json={"code": code}).status_code == 400
    assert c.post("/redeem", headers={"X-API-Key": key}, json={"code": "PC-ZZZZ-ZZZZ-ZZZZ"}).status_code == 404
    assert c.get("/cards", headers=H, params={"redeemed": "true"}).json()["cards"][0]["redeemed_by"] == tid
    # 订单流程
    assert c.post("/orders", headers=H, json={"tenant_id": "t_nope", "plan_id": "mini"}).status_code == 404
    assert c.post("/orders", headers=H, json={"tenant_id": tid, "plan_id": "nope"}).status_code == 404
    ro = c.post("/orders", headers=H, json={"tenant_id": tid, "plan_id": "mini", "note": "t"})
    oid = ro.json()["order"]["order_id"]
    assert c.post(f"/orders/{oid}/pay", headers=H, json={"external_ref": "pay-1"}).status_code == 200
    assert c.post(f"/orders/{oid}/pay", headers=H, json={}).json()["kind"] == "order_already_paid"
    o2 = c.post("/orders", headers=H, json={"tenant_id": tid, "plan_id": "mini"}).json()["order"]["order_id"]
    assert c.post(f"/orders/{o2}/cancel", headers=H).status_code == 200
    assert c.post(f"/orders/{o2}/pay", headers=H, json={}).status_code == 400
    orders = c.get("/orders", headers=H, params={"tenant_id": tid}).json()["orders"]
    assert {o["order_id"] for o in orders} == {oid, o2}
    led = c.get("/ledger", headers=H, params={"tenant_id": tid}).json()["ledger"]
    assert {x["kind"] for x in led} == {"card_redeem", "order_paid"}
    # /me/billing
    assert c.get("/me/billing").status_code == 401
    mb = c.get("/me/billing", headers={"X-API-Key": key}).json()
    assert mb["tenant"]["id"] == tid and len(mb["orders"]) == 2 and len(mb["ledger"]) == 2
    ts.close()


def test_billing_cli(tmp_path: Path):
    repo = Path(__file__).resolve().parents[1]
    bdb = str(tmp_path / "cli-bill.db")
    tdb = str(tmp_path / "cli-ten.db")

    def run(*args, ok=True):
        r = subprocess.run([sys.executable, "-m", "phonectl", "billing", *args, "--db", bdb, "--tenant-db", tdb],
                           cwd=str(repo), capture_output=True, text=True, timeout=30)
        if ok:
            assert r.returncode == 0, (args, r.stdout, r.stderr)
        return r

    plans = json.loads(run("plans").stdout)
    assert {"starter", "pro", "team"} <= {p["id"] for p in plans}
    pset = json.loads(run("plan-set", "--plan", "mini", "--name", "迷你", "--price-cents", "500",
                          "--days", "3", "--max-devices", "2", "--max-concurrency", "2",
                          "--max-tasks-per-day", "10").stdout)
    assert pset["id"] == "mini" and pset["price_cents"] == 500
    gout = run("cards-gen", "--plan", "mini", "--count", "1", "--days", "4", "--batch", "CLI").stdout
    code = next(line for line in gout.splitlines() if line.startswith("PC-"))
    # 用 phonectl tenant 建租户
    tr = subprocess.run([sys.executable, "-m", "phonectl", "tenant", "create", "--name", "CLI买家", "--db", tdb],
                        cwd=str(repo), capture_output=True, text=True, timeout=30)
    assert tr.returncode == 0, tr.stderr
    tid = json.loads(tr.stdout)["id"]
    rdm = json.loads(run("redeem", "--code", code, "--tenant-id", tid).stdout)
    assert rdm["ok"] is True and rdm["tenant"]["plan"] == "mini" and rdm["days"] == 4
    bad = run("redeem", "--code", code, "--tenant-id", tid, ok=False)
    assert bad.returncode == 1
    cards = json.loads(run("cards-list", "--batch", "CLI", "--redeemed", "true").stdout)
    assert len(cards) == 1 and cards[0]["redeemed_by"] == tid
    order = json.loads(run("order-create", "--tenant-id", tid, "--plan", "mini").stdout)
    oid = order["order_id"]
    paid = json.loads(run("order-pay", "--order", oid, "--external-ref", "x").stdout)
    assert paid["ok"] is True and paid["order"]["status"] == "paid"
    led = json.loads(run("ledger", "--tenant-id", tid).stdout)
    assert {x["kind"] for x in led} == {"card_redeem", "order_paid"}
    ref = json.loads(run("order-refund", "--order", oid, "--reason", "测试退款").stdout)
    assert ref["ok"] is True and ref["order"]["status"] == "refunded" and ref["amount_cents"] == -500
    assert run("order-refund", "--order", oid, ok=False).returncode == 1
    led2 = json.loads(run("ledger", "--tenant-id", tid).stdout)
    assert "order_refunded" in {x["kind"] for x in led2}
    # 不存在的套餐 / 坏参数返回非 0
    assert run("cards-gen", "--plan", "nope", ok=False).returncode == 1


def test_billing_webhook_and_refund_http(tmp_path: Path):
    import hashlib
    import hmac

    ts = TenantStore(tmp_path / "wt.db")
    t = ts.create_tenant("回调户")
    tid = t["id"]
    # 未配置 webhook secret → 503 fail-closed
    c0 = TestClient(create_app(admin_token=ADMIN, billing_db=str(tmp_path / "nw.db"),
                               tenant_store=ts, webhook_secret=""))
    r0 = c0.post("/payments/webhook", content=b"{}")
    assert r0.status_code == 503 and "webhook_not_configured" in r0.text

    secret = "whsec-test"
    app = create_app(admin_token=ADMIN, billing_db=str(tmp_path / "w.db"),
                     tenant_store=ts, webhook_secret=secret)
    c = TestClient(app)
    H = {"X-Billing-Admin-Token": ADMIN}
    assert c.get("/health").json()["webhook_ready"] is True
    c.post("/plans", headers=H, json={"id": "mini", "name": "迷你", "price_cents": 500, "days": 3,
                                      "max_devices": 2, "max_concurrency": 2, "max_tasks_per_day": 10})

    import time as _time

    def send(payload, sig=None, ts=None):
        raw = json.dumps(payload).encode()
        ts_s = str(int(_time.time()) if ts is None else ts)
        good = hmac.new(secret.encode(), (ts_s + ".").encode() + raw, hashlib.sha256).hexdigest()
        headers = {"Content-Type": "application/json", "X-Billing-Signature": sig if sig is not None else good,
                   "X-Billing-Timestamp": ts_s}
        return c.post("/payments/webhook", content=raw, headers=headers)

    o1 = c.post("/orders", headers=H, json={"tenant_id": tid, "plan_id": "mini"}).json()["order"]
    oid1 = o1["order_id"]
    # 签名错 → 401；金额不符 → 400 且订单仍 pending
    assert send({"order_id": oid1, "status": "paid"}, sig="deadbeef").status_code == 401
    assert c.post("/payments/webhook", content=b"{}").status_code == 400  # 缺 timestamp
    rno = c.post("/payments/webhook", content=b"{}", headers={"X-Billing-Timestamp": str(int(_time.time()))})
    assert rno.status_code == 401  # 有 timestamp 缺签名
    # 过期时间戳 → 400 timestamp_expired；非法 timestamp → 400 bad_timestamp
    stale = send({"order_id": oid1, "status": "paid"}, ts=int(_time.time()) - 1000)
    assert stale.status_code == 400 and "timestamp_expired" in stale.text
    raw_badts = json.dumps({"order_id": oid1, "status": "paid"}).encode()
    rb = c.post("/payments/webhook", content=raw_badts, headers={
        "X-Billing-Timestamp": "not-a-number", "X-Billing-Signature": "xx"})
    assert rb.status_code == 400 and "bad_timestamp" in rb.text
    # 篡改 timestamp（签名按旧 ts 计算）→ 401
    raw_ts = json.dumps({"order_id": oid1, "status": "paid"}).encode()
    tgood = int(_time.time())
    sig_old_ts = hmac.new(secret.encode(), (str(tgood) + ".").encode() + raw_ts, hashlib.sha256).hexdigest()
    rtamp = c.post("/payments/webhook", content=raw_ts, headers={
        "X-Billing-Timestamp": str(tgood + 1), "X-Billing-Signature": sig_old_ts})
    assert rtamp.status_code == 401 and "bad_signature" in rtamp.text
    rmis = send({"order_id": oid1, "status": "paid", "amount_cents": 999})
    assert rmis.status_code == 400 and "amount_mismatch" in rmis.text
    assert c.get("/orders", headers=H).json()["orders"][0]["status"] == "pending"
    # 正确 paid 回调 → 支付成功，套餐生效
    rpaid = send({"order_id": oid1, "status": "paid", "amount_cents": 500, "external_ref": "wx-9"})
    assert rpaid.status_code == 200, rpaid.text
    assert rpaid.json()["kind"] == "order_paid" and rpaid.json()["tenant"]["plan"] == "mini"
    # 重放 → 幂等
    rrep = send({"order_id": oid1, "status": "paid", "amount_cents": 500, "external_ref": "wx-9"})
    assert rrep.status_code == 200 and rrep.json()["kind"] == "order_already_paid"
    # 已支付订单收到 failed → 400 不改状态
    rfail_paid = send({"order_id": oid1, "status": "failed", "reason": "late"})
    assert rfail_paid.status_code == 400 and "order_paid" in rfail_paid.text
    assert c.get("/orders", headers=H).json()["orders"][0]["status"] == "paid"
    # 缺失字段 / 未知订单
    assert send({"order_id": oid1, "status": "weird"}).status_code == 400
    assert send({"order_id": "ord_nope", "status": "paid"}).status_code == 404
    # failed 回调：pending → failed，不可再支付
    o2 = c.post("/orders", headers=H, json={"tenant_id": tid, "plan_id": "mini"}).json()["order"]
    oid2 = o2["order_id"]
    rfail = send({"order_id": oid2, "status": "failed", "reason": "余额不足"})
    assert rfail.status_code == 200 and rfail.json()["order"]["status"] == "failed"
    rpay_failed = send({"order_id": oid2, "status": "paid", "amount_cents": 500})
    assert rpay_failed.status_code == 400 and "order_failed" in rpay_failed.text
    # 管理员退款：仅 paid 可退，重复退款 400，账本负金额
    assert c.post(f"/orders/{oid1}/refund", json={}).status_code == 401
    rr = c.post(f"/orders/{oid1}/refund", headers=H, json={"reason": "退订"})
    assert rr.status_code == 200, rr.text
    body = rr.json()
    assert body["kind"] == "order_refunded" and body["amount_cents"] == -500
    assert body["order"]["status"] == "refunded" and body["order"]["refund_reason"] == "退订"
    assert body["revoked_days"] == 3 and body["tenant"]["expired"] is True
    assert c.post(f"/orders/{oid1}/refund", headers=H, json={}).status_code == 400
    assert c.post(f"/orders/{oid2}/refund", headers=H, json={}).status_code == 400
    assert c.post("/orders/ord_nope/refund", headers=H, json={}).status_code == 404
    led = c.get("/ledger", headers=H, params={"tenant_id": tid}).json()["ledger"]
    assert "order_refunded" in {x["kind"] for x in led} and "order_paid" in {x["kind"] for x in led}
    orders = {o["order_id"]: o for o in c.get("/orders", headers=H, params={"tenant_id": tid}).json()["orders"]}
    assert orders[oid1]["status"] == "refunded" and orders[oid2]["status"] == "failed"
    # 事件日志 + event_id 去重
    o3 = c.post("/orders", headers=H, json={"tenant_id": tid, "plan_id": "mini"}).json()["order"]
    oid3 = o3["order_id"]
    ev = {"event_id": "evt-123", "order_id": oid3, "status": "paid", "amount_cents": 500}
    r1 = send(ev)
    assert r1.status_code == 200 and r1.json()["kind"] == "order_paid" and r1.json()["event_id"] == "evt-123"
    r2 = send(ev)
    assert r2.status_code == 200 and r2.json()["kind"] == "duplicate_event"
    evs = c.get("/webhook/events", headers=H).json()["events"]
    assert any(e["event_id"] == "evt-123" for e in evs)
    assert c.get("/webhook/events").status_code == 401
    ts.close()


def test_plan_downgrade_trims_excess_devices(tmp_path: Path):
    ts = TenantStore(tmp_path / "t.db")
    bs = BillingStore(tmp_path / "b.db")
    t = ts.create_tenant("降级户", max_devices=5)
    tid = t["id"]
    for d in ("d1", "d2", "d3"):
        ts.bind_device(tid, d)
    card = bs.generate_cards("starter", 1)["codes"][0]
    res = bs.redeem_card(card, tid, ts)
    assert res["ok"] is True
    assert res["tenant"]["plan"] == "starter" and res["tenant"]["max_devices"] == 1
    assert res["trimmed_devices"] == ["d2", "d3"]
    assert ts.list_tenant_devices(tid) == ["d1"]
    # 超出新上限的绑定被拒
    with pytest.raises(Exception) as e:
        ts.bind_device(tid, "d2")
    assert getattr(e.value, "code", "") == "device_limit"
    # 直接调用 reconcile_limits 幂等
    rec = ts.reconcile_limits(tid)
    assert rec["trimmed"] == [] and rec["kept"] == ["d1"]
    # 订单支付升级不裁剪（team max_devices 20）
    o = bs.create_order(tid, "team")
    paid = bs.pay_order(o["order_id"], ts)
    assert paid["ok"] is True and paid["trimmed_devices"] == []
    assert paid["tenant"]["plan"] == "team"
    ts.close()
    bs.close()


def test_refund_rolls_back_granted_days_and_permanent_tenant(tmp_path: Path):
    ts = TenantStore(tmp_path / "t.db")
    bs = BillingStore(tmp_path / "b.db")
    t = ts.create_tenant("退款户")
    tid = t["id"]
    key = ts.create_key(tid)["key"]
    t0 = __import__("time").time()
    # 两笔 pro 订单：到期 30 天 → 60 天
    o1 = bs.create_order(tid, "pro", now=t0)
    o2 = bs.create_order(tid, "pro", now=t0)
    p1 = bs.pay_order(o1["order_id"], ts, now=t0)
    p2 = bs.pay_order(o2["order_id"], ts, now=t0)
    assert p1["order"]["granted_days"] == 30 and p2["order"]["granted_days"] == 30
    assert p2["tenant"]["expires_at"] == pytest.approx(t0 + 60 * DAY)
    # 退第二笔：只扣回 30 天，剩 30 天仍有效
    r2 = bs.refund_order(o2["order_id"], ts, reason="退一笔", now=t0 + 1)
    assert r2["ok"] is True and r2["revoked_days"] == 30
    assert r2["tenant"]["expires_at"] == pytest.approx(t0 + 30 * DAY)
    assert r2["tenant"]["expired"] is False
    # 再退第一笔：扣到当前时间之前 → 立即到期
    rn_now = __import__("time").time()
    r1 = bs.refund_order(o1["order_id"], ts, reason="退完", now=rn_now)
    assert r1["revoked_days"] == 30 and r1["tenant"]["expired"] is True
    assert r1["tenant"]["expires_at"] == pytest.approx(rn_now - 1)
    # 到期后 key 失效
    rn = __import__("time").time()
    ts.update_tenant(tid, expires_at=rn - 1)
    assert ts.verify_key(key) is None
    # 永久租户（expires_at=None）退款不扣天数
    ts.update_tenant(tid, expires_at=None)
    o3 = bs.create_order(tid, "pro", now=t0)
    bs.pay_order(o3["order_id"], ts, now=t0)
    ts.update_tenant(tid, expires_at=None)
    r3 = bs.refund_order(o3["order_id"], ts, now=t0)
    assert r3["ok"] is True and r3["revoked_days"] == 0 and r3["tenant"] is None
    assert ts.get_tenant(tid)["expires_at"] is None
    # tenant_store=None（纯财务退款）不扣天数
    ts.update_tenant(tid, expires_at=t0 + 10 * DAY)
    o4 = bs.create_order(tid, "pro", now=t0)
    bs.pay_order(o4["order_id"], ts, now=t0)
    before = ts.get_tenant(tid)["expires_at"]
    r4 = bs.refund_order(o4["order_id"], None, now=t0 + 5)
    assert r4["revoked_days"] == 0 and r4["tenant"] is None
    assert ts.get_tenant(tid)["expires_at"] == before
    ts.close()
    bs.close()
