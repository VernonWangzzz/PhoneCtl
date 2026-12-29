"""tests/test_billing_pg.py — BillingStore 真实 Postgres 行为 + 并发双花/重复回调防护。"""
from __future__ import annotations

import threading
from pathlib import Path

from phonectl.db import open_db
from services.billing.store import BillingStore
from services.cloud.tenant_store import TenantStore
from tests.pg_util import isolated_schema

DAY = 86400.0


def test_billing_postgres_flow_and_ledger(postgres_dsn: str):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        db_b = open_db("/tmp/b.db", dsn=dsn, backend="postgres")
        db_t = open_db("/tmp/t.db", dsn=dsn, backend="postgres")
        bs = BillingStore(db_b)
        ts = TenantStore(db_t)
        plans = {p["id"]: p for p in bs.list_plans()}
        assert {"starter", "pro", "team"} <= set(plans)
        t = ts.create_tenant("计费租户")
        tid = t["id"]
        t0 = 1000.0
        out = bs.generate_cards("pro", 2, days=10, batch="B1", now=t0)
        assert out["count"] == 2 and len(bs.list_cards(batch="B1")) == 2
        r = bs.redeem_card(out["codes"][0].lower(), tid, ts, now=t0)
        assert r["ok"] is True and r["days"] == 10 and r["ledger_id"] >= 1
        assert r["tenant"]["plan"] == "pro" and abs(r["tenant"]["expires_at"] - (t0 + 10 * DAY)) < 1e-6
        again = bs.redeem_card(out["codes"][0], tid, ts, now=t0)
        assert again["ok"] is False and again["code"] == "card_already_redeemed"
        # 订单支付/退款/账本/回调幂等
        order = bs.create_order(tid, "pro", now=t0)
        paid = bs.pay_order(order["order_id"], ts, external_ref="ext1", now=t0 + 1)
        assert paid["ok"] and paid["kind"] == "order_paid" and paid["ledger_id"] >= 1
        assert paid["order"]["status"] == "paid" and paid["order"]["granted_days"] == 30
        assert bs.pay_order(order["order_id"], ts, now=t0 + 2)["kind"] == "order_already_paid"
        rf = bs.refund_order(order["order_id"], ts, reason="test", now=t0 + 3)
        assert rf["ok"] and rf["amount_cents"] == -9900 and rf["ledger_id"] >= 1
        assert rf["order"]["status"] == "refunded"
        assert bs.refund_order(order["order_id"], ts, now=t0 + 4)["code"] == "order_refunded"
        led = bs.list_ledger(tid)
        assert {x["kind"] for x in led} == {"card_redeem", "order_paid", "order_refunded"}
        w1 = bs.record_webhook_event("ev1", order["order_id"], "paid", {"a": 1}, now=t0)
        w2 = bs.record_webhook_event("ev1", order["order_id"], "paid", {"a": 1}, now=t0 + 1)
        assert w1["duplicate"] is False and w2["duplicate"] is True
        assert bs.list_webhook_events()[0]["payload"] == {"a": 1}
        db_b.close()
        db_t.close()


def _spawn(n: int, fn):
    results: list = []
    errs: list[Exception] = []
    lock = threading.Lock()

    def wrap(i: int) -> None:
        try:
            r = fn(i)
            with lock:
                results.append(r)
        except Exception as exc:  # noqa: BLE001
            with lock:
                errs.append(exc)

    ts = [threading.Thread(target=wrap, args=(i,)) for i in range(n)]
    [x.start() for x in ts]
    [x.join() for x in ts]
    return results, errs


def test_billing_postgres_concurrent_double_spend_protection(postgres_dsn: str):
    with isolated_schema(postgres_dsn) as (_schema, dsn):
        db_b = open_db("/tmp/b.db", dsn=dsn, backend="postgres")
        db_t = open_db("/tmp/t.db", dsn=dsn, backend="postgres")
        bs = BillingStore(db_b)
        ts = TenantStore(db_t)
        t = ts.create_tenant("并发计费")
        tid = t["id"]
        t0 = 5000.0
        code = bs.generate_cards("pro", 1, days=10, batch="C", now=t0)["codes"][0]

        # 同一卡密 6 线程并发兑换：仅一个成功，租户只续期一次，账本一条
        res, errs = _spawn(6, lambda i: bs.redeem_card(code, tid, ts, now=t0 + i))
        assert not errs, errs
        ok = [r for r in res if r.get("ok")]
        bad = [r for r in res if not r.get("ok")]
        assert len(ok) == 1 and len(bad) == 5
        assert all(r["code"] == "card_already_redeemed" for r in bad)
        ten = ts.get_tenant(tid)
        # 胜出线程的 now=t0+i (0..5) 决定到期基准，只应续期一次（10 天）
        assert (t0 + 10 * DAY) <= ten["expires_at"] <= (t0 + 5 + 10 * DAY)
        led = bs.list_ledger(tid)
        assert [x["kind"] for x in led].count("card_redeem") == 1

        # 同一订单 6 线程并发支付：仅一次 order_paid，账本一条
        order = bs.create_order(tid, "pro", now=t0)
        pres, perrs = _spawn(6, lambda i: bs.pay_order(order["order_id"], ts, now=t0 + 10 + i))
        assert not perrs, perrs
        paid = [r for r in pres if r.get("kind") == "order_paid"]
        assert len(paid) == 1
        assert all(r.get("ok") for r in pres)
        assert [x["kind"] for x in bs.list_ledger(tid)].count("order_paid") == 1
        # 同一订单 6 线程并发退款：仅一次 refunded，账本一条负金额
        rres, rerrs = _spawn(6, lambda i: bs.refund_order(order["order_id"], ts, reason="r", now=t0 + 20 + i))
        assert not rerrs, rerrs
        refunded = [r for r in rres if r.get("ok") and r.get("kind") == "order_refunded"]
        assert len(refunded) == 1
        assert all((r.get("ok") or r.get("code") == "order_refunded") for r in rres)
        assert [x["kind"] for x in bs.list_ledger(tid)].count("order_refunded") == 1

        # 回调幂等：6 线程同 event_id 仅一条落库
        wres, werrs = _spawn(6, lambda i: bs.record_webhook_event("ev-race", order["order_id"], "paid", {"n": i}))
        assert not werrs, werrs
        assert len([r for r in wres if r.get("duplicate") is False]) == 1
        assert len([r for r in wres if r.get("duplicate") is True]) == 5
        assert len(bs.list_webhook_events()) == 1
        db_b.close()
        db_t.close()
