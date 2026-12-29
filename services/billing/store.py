"""计费/卡密/订单存储（M22，SQLite）：套餐、兑换卡密、订单、账本。

- 卡密明文只在生成时返回一次，库中只存 SHA-256 哈希 + 末 4 位（tail）。
- 兑换/订单支付会把套餐写入租户（配额 + remote_methods + 订阅到期时间 expires_at）。
- 金额单位为分（cents），天数按 UTC 秒累加（从 max(now, 当前到期) 起算）。
"""
from __future__ import annotations

import hashlib
import json
import secrets
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from phonectl.db import Database, IntegrityError, open_db

from services.cloud.tenant_store import KNOWN_REMOTE_METHODS, TenantError

SCHEMA = """
CREATE TABLE IF NOT EXISTS plans (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  price_cents INTEGER NOT NULL DEFAULT 0,
  days INTEGER NOT NULL DEFAULT 30,
  max_devices INTEGER NOT NULL DEFAULT 1,
  max_concurrency INTEGER NOT NULL DEFAULT 1,
  max_tasks_per_day INTEGER NOT NULL DEFAULT 0,
  remote_methods TEXT,
  description TEXT NOT NULL DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS cards (
  code_hash TEXT PRIMARY KEY,
  tail TEXT NOT NULL,
  plan_id TEXT NOT NULL,
  days INTEGER,
  batch TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  expires_at REAL,
  redeemed_by TEXT,
  redeemed_at REAL,
  note TEXT
);
CREATE TABLE IF NOT EXISTS orders (
  order_id TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL,
  plan_id TEXT NOT NULL,
  amount_cents INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  created_at REAL NOT NULL,
  paid_at REAL,
  external_ref TEXT,
  note TEXT,
  refunded_at REAL,
  refund_reason TEXT,
  granted_days INTEGER
);
CREATE TABLE IF NOT EXISTS ledger (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  amount_cents INTEGER NOT NULL DEFAULT 0,
  days INTEGER NOT NULL DEFAULT 0,
  ref TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  note TEXT
);
CREATE TABLE IF NOT EXISTS webhook_events (
  event_id TEXT PRIMARY KEY,
  order_id TEXT NOT NULL,
  status TEXT NOT NULL,
  received_at REAL NOT NULL,
  payload TEXT NOT NULL
);
"""

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
FULL_REMOTE = list(KNOWN_REMOTE_METHODS)
DEFAULT_PLANS = [
    {"id": "starter", "name": "入门版", "price_cents": 0, "days": 30, "max_devices": 1,
     "max_concurrency": 1, "max_tasks_per_day": 1000,
     "remote_methods": ["list_devices", "observe", "screenshot", "flows_list"], "description": "入门"},
    {"id": "pro", "name": "专业版", "price_cents": 9900, "days": 30, "max_devices": 5,
     "max_concurrency": 2, "max_tasks_per_day": 5000, "remote_methods": FULL_REMOTE, "description": "专业"},
    {"id": "team", "name": "团队版", "price_cents": 29900, "days": 30, "max_devices": 20,
     "max_concurrency": 5, "max_tasks_per_day": 50000, "remote_methods": FULL_REMOTE, "description": "团队"},
]


class BillingError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _hash_code(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _now(now: float | None) -> float:
    return datetime.now(timezone.utc).timestamp() if now is None else float(now)


class BillingStore:
    def __init__(self, path: "Path | str | Database", *, seed_plans: bool = True):
        self._owns_db = not isinstance(path, Database)
        if isinstance(path, Database):
            self.db = path
            self.path = Path("postgres")
        else:
            self.path = Path(path)
            self.db = open_db(self.path, dsn=os.environ.get("PHONECTL_BILLING_DSN") or None)
        self._lock = self.db.lock
        self._conn = self.db.conn
        self.db.init_schema(SCHEMA)
        with self._lock:
            ocols = self.db.table_columns("orders")
            if "refunded_at" not in ocols:
                self._conn.execute("ALTER TABLE orders ADD COLUMN refunded_at REAL")
            if "refund_reason" not in ocols:
                self._conn.execute("ALTER TABLE orders ADD COLUMN refund_reason TEXT")
            if "granted_days" not in ocols:
                self._conn.execute("ALTER TABLE orders ADD COLUMN granted_days INTEGER")
            self._conn.commit()
        if seed_plans:
            for p in DEFAULT_PLANS:
                try:
                    self.upsert_plan(p, overwrite=False)
                except BillingError:
                    pass

    def close(self) -> None:
        if self._owns_db:
            self.db.close()

    def _insert_ledger(self, tenant_id: str, kind: str, amount_cents: int, days: int,
                       ref: str, created_at: float, note: str | None) -> int:
        sql = ("INSERT INTO ledger (tenant_id, kind, amount_cents, days, ref, created_at, note) "
               "VALUES (?,?,?,?,?,?,?)")
        params = (tenant_id, kind, amount_cents, days, ref, created_at, note)
        if self.db.backend == "postgres":
            row = self._conn.execute(sql + " RETURNING id", params).fetchone()
            return int(row["id"])
        cur = self._conn.execute(sql, params)
        return int(cur.lastrowid)

    # ---- 套餐 ----
    @staticmethod
    def _plan(row: Any) -> dict[str, Any]:
        d = dict(row)
        d["active"] = bool(d.get("active"))
        raw = d.get("remote_methods")
        if raw is None:
            d["remote_methods"] = None
        else:
            try:
                parsed = json.loads(raw)
                d["remote_methods"] = [str(x) for x in parsed] if isinstance(parsed, list) else None
            except Exception:  # noqa: BLE001
                d["remote_methods"] = None
        return d

    def upsert_plan(self, plan: dict[str, Any], *, overwrite: bool = True) -> dict[str, Any]:
        pid = str(plan.get("id") or "").strip()
        if not pid or len(pid) > 64:
            raise BillingError("bad_plan", "套餐 id 必须 1-64 字符")
        name = str(plan.get("name") or pid)
        days = int(plan.get("days") or 30)
        md = int(plan.get("max_devices") or 1)
        mc = int(plan.get("max_concurrency") or 1)
        mt = int(plan.get("max_tasks_per_day") or 0)
        if days < 1 or md < 1 or mc < 1 or mt < 0 or int(plan.get("price_cents") or 0) < 0:
            raise BillingError("bad_plan", "套餐天数/配额/价格不合法")
        rm = plan.get("remote_methods")
        if rm is not None:
            rm = list(dict.fromkeys(str(x).strip() for x in rm if str(x).strip()))
            bad = [x for x in rm if x not in KNOWN_REMOTE_METHODS]
            if bad:
                raise BillingError("bad_remote_methods", f"未知远程方法: {', '.join(bad)}")
        active = 1 if plan.get("active", True) else 0
        vals = {"id": pid, "name": name, "price_cents": int(plan.get("price_cents") or 0), "days": days,
                "max_devices": md, "max_concurrency": mc, "max_tasks_per_day": mt,
                "remote_methods": json.dumps(rm) if rm is not None else None,
                "description": str(plan.get("description") or ""), "active": active}
        with self._lock:
            exists = self._conn.execute("SELECT 1 FROM plans WHERE id=?", (pid,)).fetchone() is not None
            if exists and not overwrite:
                row = self._conn.execute("SELECT * FROM plans WHERE id=?", (pid,)).fetchone()
                return self._plan(row)
            self._conn.execute(
                """INSERT INTO plans (id, name, price_cents, days, max_devices, max_concurrency, max_tasks_per_day, remote_methods, description, active)
                   VALUES (:id,:name,:price_cents,:days,:max_devices,:max_concurrency,:max_tasks_per_day,:remote_methods,:description,:active)
                   ON CONFLICT(id) DO UPDATE SET
                     name=excluded.name, price_cents=excluded.price_cents, days=excluded.days,
                     max_devices=excluded.max_devices, max_concurrency=excluded.max_concurrency,
                     max_tasks_per_day=excluded.max_tasks_per_day, remote_methods=excluded.remote_methods,
                     description=excluded.description, active=excluded.active""", vals)
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM plans WHERE id=?", (pid,)).fetchone()
        return self._plan(row)

    def list_plans(self, *, active_only: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            q = "SELECT * FROM plans" + (" WHERE active=1" if active_only else "") + " ORDER BY price_cents, id"
            rows = self._conn.execute(q).fetchall()
        return [self._plan(r) for r in rows]

    def get_plan(self, plan_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM plans WHERE id=?", (plan_id,)).fetchone()
        return self._plan(row) if row else None

    # ---- 卡密 ----
    @staticmethod
    def _gen_code() -> str:
        groups = ["".join(secrets.choice(CODE_ALPHABET) for _ in range(4)) for _ in range(3)]
        return "PC-" + "-".join(groups)

    def generate_cards(self, plan_id: str, count: int, *, days: int | None = None,
                       batch: str | None = None, expires_at: float | None = None,
                       note: str | None = None, now: float | None = None) -> dict[str, Any]:
        plan = self.get_plan(plan_id)
        if plan is None:
            raise BillingError("plan_not_found", f"套餐不存在: {plan_id}")
        if count < 1 or count > 1000:
            raise BillingError("bad_count", "count 必须在 1..1000")
        if days is not None and int(days) < 1:
            raise BillingError("bad_days", "days 必须 >= 1")
        ts = _now(now)
        b = batch or ("B" + datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y%m%d%H%M%S") + "-" + secrets.token_hex(2))
        codes: list[str] = []
        rows: list[dict[str, Any]] = []
        with self._lock:
            for _ in range(count):
                code = self._gen_code()
                h = _hash_code(code)
                try:
                    self._conn.execute(
                        "INSERT INTO cards (code_hash, tail, plan_id, days, batch, created_at, expires_at, note) VALUES (?,?,?,?,?,?,?,?)",
                        (h, code[-4:], plan_id, int(days) if days is not None else None, b, ts, expires_at, note))
                except IntegrityError:
                    self._conn.rollback()
                    continue
                codes.append(code)
                rows.append({"tail": code[-4:], "plan_id": plan_id, "batch": b})
            self._conn.commit()
        return {"ok": True, "batch": b, "plan_id": plan_id, "count": len(codes), "codes": codes,
                "cards": rows, "expires_at": expires_at}

    def list_cards(self, *, batch: str | None = None, redeemed: bool | None = None) -> list[dict[str, Any]]:
        q = "SELECT code_hash, tail, plan_id, days, batch, created_at, expires_at, redeemed_by, redeemed_at, note FROM cards WHERE 1=1"
        params: list[Any] = []
        if batch is not None:
            q += " AND batch=?"
            params.append(batch)
        if redeemed is True:
            q += " AND redeemed_at IS NOT NULL"
        elif redeemed is False:
            q += " AND redeemed_at IS NULL"
        q += " ORDER BY created_at, tail"
        with self._lock:
            rows = self._conn.execute(q, params).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["code_hash"] = d["code_hash"][:8] + "…"
            d["redeemed"] = d.get("redeemed_at") is not None
            out.append(d)
        return out

    @staticmethod
    def _normalize_code(code: str) -> str:
        c = (code or "").strip().upper()
        if not c:
            raise BillingError("bad_code", "卡密不能为空")
        return c

    def _apply_plan(self, tenant_store: Any, tenant_id: str, plan: dict[str, Any], days: int,
                    now: float) -> tuple[dict[str, Any], list[str]]:
        t = tenant_store.get_tenant(tenant_id)
        if t is None:
            raise BillingError("tenant_not_found", f"租户不存在: {tenant_id}")
        base = max(now, float(t.get("expires_at") or now))
        new_exp = base + float(days) * 86400.0
        try:
            tenant = tenant_store.update_tenant(
                tenant_id, plan=plan["id"], max_devices=plan["max_devices"],
                max_concurrency=plan["max_concurrency"], max_tasks_per_day=plan["max_tasks_per_day"],
                remote_methods=plan.get("remote_methods"), expires_at=new_exp)
            trimmed: list[str] = []
            if hasattr(tenant_store, "reconcile_limits"):
                rec = tenant_store.reconcile_limits(tenant_id)
                tenant = rec["tenant"]
                trimmed = list(rec.get("trimmed") or [])
            return tenant, trimmed
        except TenantError as exc:
            raise BillingError(exc.code, exc.message) from exc

    def redeem_card(self, code: str, tenant_id: str, tenant_store: Any,
                    *, now: float | None = None) -> dict[str, Any]:
        c = self._normalize_code(code)
        ts = _now(now)
        h = _hash_code(c)
        pg = self.db.backend == "postgres"
        with self._lock:
            try:
                if pg:
                    row = self._conn.execute("SELECT * FROM cards WHERE code_hash=? FOR UPDATE", (h,)).fetchone()
                else:
                    row = self._conn.execute("SELECT * FROM cards WHERE code_hash=?", (h,)).fetchone()
                def _done(res: dict[str, Any], rollback: bool = True) -> dict[str, Any]:
                    if pg:
                        if rollback:
                            self._conn.rollback()
                        else:
                            self._conn.commit()
                    return res
                if row is None:
                    return _done({"ok": False, "code": "card_not_found", "message": "卡密不存在"})
                if row["redeemed_at"] is not None:
                    return _done({"ok": False, "code": "card_already_redeemed",
                                  "message": f"卡密已兑换（租户 {row['redeemed_by']}）"})
                if row["expires_at"] is not None and ts >= float(row["expires_at"]):
                    return _done({"ok": False, "code": "card_expired", "message": "卡密已过期"})
                plan = self.get_plan(row["plan_id"])
                if plan is None or not plan["active"]:
                    return _done({"ok": False, "code": "plan_unavailable",
                                  "message": f"套餐不可用: {row['plan_id']}"})
                days = int(row["days"]) if row["days"] is not None else int(plan["days"])
                cur = self._conn.execute(
                    "UPDATE cards SET redeemed_by=?, redeemed_at=? WHERE code_hash=? AND redeemed_at IS NULL",
                    (tenant_id, ts, h))
                if cur.rowcount == 0:
                    return _done({"ok": False, "code": "card_already_redeemed", "message": "卡密已被兑换"})
                try:
                    tenant, trimmed = self._apply_plan(tenant_store, tenant_id, plan, days, ts)
                except BillingError as exc:
                    return _done({"ok": False, "code": exc.code, "message": exc.message})
                ledger_id = self._insert_ledger(
                    tenant_id, "card_redeem", 0, days, f"card:{row['batch']}:{row['tail']}", ts,
                    f"套餐 {plan['id']}")
                if pg:
                    self._conn.commit()
                else:
                    self._conn.commit()
                return {"ok": True, "kind": "card_redeem", "plan": plan, "days": days,
                        "tenant": tenant, "trimmed_devices": trimmed, "ledger_id": ledger_id,
                        "card": {"tail": row["tail"], "batch": row["batch"], "plan_id": row["plan_id"]}}
            except Exception:
                if pg:
                    self._conn.rollback()
                else:
                    self._conn.rollback()
                raise

    # ---- 订单 ----
    def create_order(self, tenant_id: str, plan_id: str, *, amount_cents: int | None = None,
                     note: str | None = None, now: float | None = None) -> dict[str, Any]:
        plan = self.get_plan(plan_id)
        if plan is None:
            raise BillingError("plan_not_found", f"套餐不存在: {plan_id}")
        amt = int(plan["price_cents"] if amount_cents is None else amount_cents)
        if amt < 0:
            raise BillingError("bad_amount", "amount_cents 不能为负")
        ts = _now(now)
        oid = "ord_" + datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y%m%d%H%M%S") + "_" + secrets.token_hex(3)
        with self._lock:
            self._conn.execute(
                "INSERT INTO orders (order_id, tenant_id, plan_id, amount_cents, status, created_at, note) VALUES (?,?,?,?,?,?,?)",
                (oid, tenant_id, plan_id, amt, "pending", ts, note))
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM orders WHERE order_id=?", (oid,)).fetchone()
        return dict(row)

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM orders WHERE order_id=?", (order_id,)).fetchone()
        return dict(row) if row else None

    def list_orders(self, tenant_id: str | None = None) -> list[dict[str, Any]]:
        q = "SELECT * FROM orders"
        params: list[Any] = []
        if tenant_id:
            q += " WHERE tenant_id=?"
            params.append(tenant_id)
        q += " ORDER BY created_at DESC"
        with self._lock:
            rows = self._conn.execute(q, params).fetchall()
        return [dict(r) for r in rows]

    def pay_order(self, order_id: str, tenant_store: Any, *, external_ref: str | None = None,
                  now: float | None = None) -> dict[str, Any]:
        ts = _now(now)
        pg = self.db.backend == "postgres"
        with self._lock:
            try:
                if pg:
                    o = self._conn.execute("SELECT * FROM orders WHERE order_id=? FOR UPDATE",
                                           (order_id,)).fetchone()
                else:
                    o = self._conn.execute("SELECT * FROM orders WHERE order_id=?", (order_id,)).fetchone()
                if o is None:
                    if pg:
                        self._conn.rollback()
                    return {"ok": False, "code": "order_not_found", "message": "订单不存在"}
                od = dict(o)
                if od["status"] == "paid":
                    if pg:
                        self._conn.rollback()
                    return {"ok": True, "kind": "order_already_paid", "order": od,
                            "tenant": tenant_store.get_tenant(od["tenant_id"])}
                if od["status"] != "pending":
                    if pg:
                        self._conn.rollback()
                    return {"ok": False, "code": f"order_{od['status']}",
                            "message": f"订单状态为 {od['status']}，不能支付"}
                plan = self.get_plan(od["plan_id"])
                if plan is None or not plan["active"]:
                    if pg:
                        self._conn.rollback()
                    return {"ok": False, "code": "plan_unavailable", "message": f"套餐不可用: {od['plan_id']}"}
                days = int(plan["days"])
                cur = self._conn.execute(
                    "UPDATE orders SET status='paid', paid_at=?, external_ref=?, granted_days=? "
                    "WHERE order_id=? AND status='pending'", (ts, external_ref, days, order_id))
                if cur.rowcount == 0:
                    if pg:
                        self._conn.rollback()
                    return {"ok": False, "code": "order_not_pending", "message": "订单状态已变化"}
                try:
                    tenant, trimmed = self._apply_plan(tenant_store, od["tenant_id"], plan, days, ts)
                except BillingError as exc:
                    if pg:
                        self._conn.rollback()
                    return {"ok": False, "code": exc.code, "message": exc.message}
                ledger_id = self._insert_ledger(
                    od["tenant_id"], "order_paid", int(od["amount_cents"]), days, order_id, ts,
                    f"套餐 {plan['id']}")
                self._conn.commit()
                row = self._conn.execute("SELECT * FROM orders WHERE order_id=?", (order_id,)).fetchone()
                return {"ok": True, "kind": "order_paid", "order": dict(row), "tenant": tenant,
                        "days": days, "trimmed_devices": trimmed, "ledger_id": ledger_id}
            except Exception:
                self._conn.rollback()
                raise

    def cancel_order(self, order_id: str) -> dict[str, Any]:
        o = self.get_order(order_id)
        if o is None:
            return {"ok": False, "code": "order_not_found", "message": "订单不存在"}
        if o["status"] != "pending":
            return {"ok": False, "code": f"order_{o['status']}", "message": f"订单状态为 {o['status']}，不能取消"}
        with self._lock:
            self._conn.execute("UPDATE orders SET status='cancelled' WHERE order_id=?", (order_id,))
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM orders WHERE order_id=?", (order_id,)).fetchone()
        return {"ok": True, "kind": "order_cancelled", "order": dict(row)}

    def fail_order(self, order_id: str, *, reason: str | None = None) -> dict[str, Any]:
        """支付失败回调：仅 pending → failed；不写账本。"""
        o = self.get_order(order_id)
        if o is None:
            return {"ok": False, "code": "order_not_found", "message": "订单不存在"}
        if o["status"] != "pending":
            return {"ok": False, "code": f"order_{o['status']}", "message": f"订单状态为 {o['status']}，不能标记失败"}
        with self._lock:
            self._conn.execute(
                "UPDATE orders SET status='failed', note=COALESCE(note, ?) WHERE order_id=?",
                (reason, order_id))
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM orders WHERE order_id=?", (order_id,)).fetchone()
        return {"ok": True, "kind": "order_failed", "order": dict(row)}

    def refund_order(self, order_id: str, tenant_store: Any = None, *, reason: str | None = None,
                     now: float | None = None) -> dict[str, Any]:
        """整单退款：仅 paid → refunded；写负金额账本。

        若给出 tenant_store 且订单记录有 granted_days，会从租户 expires_at 扣回对应天数
        （扣到当前时间之前则立即到期；永久租户 expires_at=None 不处理）；套餐/配额不自动回退。
        """
        ts = _now(now)
        o = self.get_order(order_id)
        if o is None:
            return {"ok": False, "code": "order_not_found", "message": "订单不存在"}
        if o["status"] == "refunded":
            return {"ok": False, "code": "order_refunded", "message": "订单已退款"}
        if o["status"] != "paid":
            return {"ok": False, "code": "order_not_paid", "message": f"订单状态为 {o['status']}，不能退款"}
        with self._lock:
            cur = self._conn.execute(
                "UPDATE orders SET status='refunded', refunded_at=?, refund_reason=? WHERE order_id=? AND status='paid'",
                (ts, reason, order_id))
            if cur.rowcount == 0:
                self._conn.rollback()
                return {"ok": False, "code": "order_refunded", "message": "订单已退款"}
            ledger_id = self._insert_ledger(
                o["tenant_id"], "order_refunded", -int(o["amount_cents"]), 0, order_id, ts,
                f"退款 {o['plan_id']}" + (f": {reason}" if reason else ""))
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM orders WHERE order_id=?", (order_id,)).fetchone()
        revoked_days = 0
        tenant_after = None
        gd = o.get("granted_days")
        if tenant_store is not None and gd:
            t = tenant_store.get_tenant(o["tenant_id"])
            if t is not None and t.get("expires_at") is not None:
                new_exp = float(t["expires_at"]) - float(int(gd)) * 86400.0
                if new_exp <= ts:
                    new_exp = ts - 1.0
                tenant_after = tenant_store.update_tenant(o["tenant_id"], expires_at=new_exp)
                revoked_days = int(gd)
        return {"ok": True, "kind": "order_refunded", "order": dict(row),
                "amount_cents": -int(o["amount_cents"]), "ledger_id": ledger_id,
                "revoked_days": revoked_days, "tenant": tenant_after}

    def get_webhook_event(self, event_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM webhook_events WHERE event_id=?", (event_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        try:
            d["payload"] = json.loads(d.get("payload") or "{}")
        except Exception:  # noqa: BLE001
            pass
        return d

    def record_webhook_event(self, event_id: str, order_id: str, status: str,
                             payload: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
        ts = _now(now)
        with self._lock:
            row = self._conn.execute("SELECT * FROM webhook_events WHERE event_id=?", (event_id,)).fetchone()
            if row is not None:
                d = dict(row)
                try:
                    d["payload"] = json.loads(d.get("payload") or "{}")
                except Exception:  # noqa: BLE001
                    pass
                return {"ok": True, "duplicate": True, "event": d}
            try:
                self._conn.execute(
                    "INSERT INTO webhook_events (event_id, order_id, status, received_at, payload) VALUES (?,?,?,?,?)",
                    (event_id, order_id, status, ts, json.dumps(payload, ensure_ascii=False)))
                self._conn.commit()
            except IntegrityError:
                self._conn.rollback()
                row2 = self._conn.execute("SELECT * FROM webhook_events WHERE event_id=?", (event_id,)).fetchone()
                d = dict(row2)
                try:
                    d["payload"] = json.loads(d.get("payload") or "{}")
                except Exception:  # noqa: BLE001
                    pass
                return {"ok": True, "duplicate": True, "event": d}
            row = self._conn.execute("SELECT * FROM webhook_events WHERE event_id=?", (event_id,)).fetchone()
        d = dict(row)
        try:
            d["payload"] = json.loads(d.get("payload") or "{}")
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True, "duplicate": False, "event": d}

    def list_webhook_events(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM webhook_events ORDER BY received_at DESC LIMIT ?",
                (max(1, min(int(limit), 1000)),)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["payload"] = json.loads(d.get("payload") or "{}")
            except Exception:  # noqa: BLE001
                pass
            out.append(d)
        return out

    def list_ledger(self, tenant_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        q = "SELECT * FROM ledger"
        params: list[Any] = []
        if tenant_id:
            q += " WHERE tenant_id=?"
            params.append(tenant_id)
        q += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, min(int(limit), 1000)))
        with self._lock:
            rows = self._conn.execute(q, params).fetchall()
        return [dict(r) for r in rows]
