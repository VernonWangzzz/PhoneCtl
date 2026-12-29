"""tests/test_audit_archive_alerts.py — 审计归档/签名/告警。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from phonectl.cli import main as cli_main
from services.audit.alerts import (
    AlertRuleError,
    _post_json as alerts_post_json,
    check_and_notify,
    dispatch_alerts,
    evaluate_alerts,
    load_rules,
    validate_rules,
)
from services.audit.app import create_app as create_audit_app
from services.audit.archive import (
    ArchiveError,
    export_archive,
    iter_archive_events,
    verify_archive,
)
from services.audit.store import AuditStore


def _seed(store: AuditStore) -> None:
    for i, ts in enumerate((100.0, 200.0, 300.0, 400.0), start=1):
        store.record(service="control", actor_type="tenant", actor_id=f"t_{i}", action="http.post",
                     target_id=f"/devices/d{i}/tap", result="200", detail={"status_code": 200, "n": i}, ts=ts)


# ---------------------------------------------------------------- 归档
def test_archive_export_verify_and_prune(tmp_path: Path):
    st = AuditStore(tmp_path / "a.db")
    _seed(st)
    out = tmp_path / "arch"
    res = export_archive(st, 300.0, out)
    assert res["ok"] and res["count"] == 2 and res["pruned"] == 0 and res["truncated"] is False
    p = Path(res["archive"])
    assert p.is_file() and p.name.startswith("audit-archive-") and p.suffix == ".jsonl"
    mpath = Path(res["manifest"])
    assert mpath.is_file() and mpath.name == p.name + ".manifest.json"
    m = json.loads(mpath.read_text())
    assert m["format"] == "phonectl-audit-archive" and m["version"] == 1
    assert m["count"] == 2 and m["first_id"] == 1 and m["last_id"] == 2
    assert m["min_ts"] == 100.0 and m["max_ts"] == 200.0 and m["before_ts"] == 300.0
    assert m["signature"] == {"alg": "none", "value": "", "key_id": ""}
    ids = [e["id"] for e in iter_archive_events(p)]
    assert ids == [1, 2]
    ev = list(iter_archive_events(p))[0]
    assert ev["detail"] == {"status_code": 200, "n": 1} and ev["service"] == "control"
    v = verify_archive(p)
    assert v["ok"] and v["sha256_ok"] and v["count_ok"] and v["name_ok"]
    assert v["signature_alg"] == "none" and v["verified"] is False and v["count"] == 2
    # 未 prune：库里仍是 4 条
    assert st.count() == 4
    # prune：导出 ts<350（id 1..3）并删除，剩余 id 4
    res2 = export_archive(st, 350.0, out, prune=True)
    assert res2["count"] == 3 and res2["pruned"] == 3
    assert st.count() == 1 and [r["id"] for r in st.query()] == [4]
    # 同名秒内文件不覆盖（第二次导出生成不同文件名）
    res3 = export_archive(st, 1000.0, out)
    assert res3["archive"] != res2["archive"] and Path(res3["archive"]).is_file()
    st.close()


def test_archive_hmac_signature_verify_and_tamper(tmp_path: Path):
    st = AuditStore(tmp_path / "a.db")
    _seed(st)
    out = tmp_path / "arch"
    res = export_archive(st, 500.0, out, hmac_secret="s3cret", key_id="audit-key-1")
    assert res["signature"]["alg"] == "hmac-sha256" and res["signature"]["key_id"] == "audit-key-1"
    p = Path(res["archive"])
    v = verify_archive(p, hmac_secret="s3cret")
    assert v["ok"] and v["verified"] and v["signature_ok"] and v["signature_alg"] == "hmac-sha256"
    # 错密钥 / 缺密钥
    bad = verify_archive(p, hmac_secret="wrong")
    assert not bad["ok"] and not bad["signature_ok"] and bad["sha256_ok"]
    with pytest.raises(ArchiveError) as e:
        verify_archive(p)
    assert e.value.code == "verify_key_missing"
    # 篡改归档内容：sha 与 count 失败
    p.write_text(p.read_text(encoding="utf-8") + '{"id":99}\n', encoding="utf-8")
    t = verify_archive(p, hmac_secret="s3cret")
    assert not t["ok"] and not t["sha256_ok"] and not t["count_ok"]
    # 篡改 manifest 字段（保持文件不动）：sha/count 仍过但签名失效
    res2 = export_archive(st, 500.0, out, hmac_secret="s3cret")
    p2 = Path(res2["archive"])
    mp2 = Path(res2["manifest"])
    m2 = json.loads(mp2.read_text())
    m2["created_at"] = "1999-01-01 00:00:00"
    mp2.write_text(json.dumps(m2))
    v2 = verify_archive(p2, hmac_secret="s3cret")
    assert v2["sha256_ok"] and v2["count_ok"] and not v2["signature_ok"] and not v2["ok"]
    # 错误路径
    with pytest.raises(ArchiveError) as e:
        verify_archive(tmp_path / "nope.jsonl", hmac_secret="x")
    assert e.value.code == "archive_not_found"
    with pytest.raises(ArchiveError) as e:
        verify_archive(p2, hmac_secret="s3cret", manifest_path=tmp_path / "nope.manifest.json")
    assert e.value.code == "manifest_not_found"
    st.close()


def test_archive_ed25519_signature(tmp_path: Path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    def keypair(name: str) -> tuple[Path, Path]:
        priv = Ed25519PrivateKey.generate()
        pp = tmp_path / f"{name}-priv.pem"
        pub = tmp_path / f"{name}-pub.pem"
        pp.write_bytes(priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
        pub.write_bytes(priv.public_key().public_bytes(serialization.Encoding.PEM,
                                                       serialization.PublicFormat.SubjectPublicKeyInfo))
        return pp, pub

    priv_p, pub_p = keypair("k1")
    _, other_pub = keypair("k2")
    st = AuditStore(tmp_path / "a.db")
    _seed(st)
    res = export_archive(st, 500.0, tmp_path / "arch", sign_key_path=priv_p)
    sig = res["signature"]
    assert sig["alg"] == "ed25519" and sig["key_id"].startswith("ed25519:") and len(sig["value"]) == 128
    p = Path(res["archive"])
    v = verify_archive(p, pub_key_path=pub_p)
    assert v["ok"] and v["verified"] and v["signature_ok"] and v["signature_alg"] == "ed25519"
    # 错公钥
    bad = verify_archive(p, pub_key_path=other_pub)
    assert not bad["ok"] and not bad["signature_ok"]
    # 缺公钥
    with pytest.raises(ArchiveError) as e:
        verify_archive(p)
    assert e.value.code == "verify_key_missing"
    # 篡改 manifest 签名字段
    mp = Path(res["manifest"])
    m = json.loads(mp.read_text())
    m["signature"]["value"] = "00" * 64
    mp.write_text(json.dumps(m))
    assert not verify_archive(p, pub_key_path=pub_p)["signature_ok"]
    # 私钥不存在 / 非 Ed25519 私钥
    with pytest.raises(ArchiveError) as e:
        export_archive(st, 500.0, tmp_path / "arch2", sign_key_path=tmp_path / "missing.pem")
    assert e.value.code == "sign_key_not_found"
    st.close()


# ---------------------------------------------------------------- 告警规则
def test_alert_rules_validation_and_loading(tmp_path: Path, monkeypatch):
    assert validate_rules([]) == []
    rules = validate_rules([{"name": "r1", "service": "control", "result": "401", "threshold": 3,
                             "window_seconds": 60, "cooldown_seconds": 0}])
    assert rules == [{"name": "r1", "threshold": 3, "window_seconds": 60, "cooldown_seconds": 0,
                      "filters": {"service": "control", "result": "401"}}]
    # 默认值
    d = validate_rules([{"name": "d"}])[0]
    assert d["threshold"] == 5 and d["window_seconds"] == 300 and d["cooldown_seconds"] == 300 and d["filters"] == {}
    for bad in ([{"threshold": 1}], [{"name": "x"}, {"name": "x"}], [{"name": "x", "threshold": 0}],
                [{"name": "x", "window_seconds": 0}], [{"name": "x", "cooldown_seconds": -1}], {"name": "x"}):
        with pytest.raises(AlertRuleError):
            validate_rules(bad)
    # load_rules：JSON 文本 / 文件 / env / 缺失 / 非法
    txt = json.dumps([{"name": "a", "threshold": 2}])
    assert load_rules(txt)[0]["name"] == "a"
    f = tmp_path / "rules.json"
    f.write_text(txt, encoding="utf-8")
    assert load_rules(str(f))[0]["threshold"] == 2
    monkeypatch.setenv("PHONECTL_AUDIT_ALERT_RULES", str(f))
    assert load_rules(None)[0]["name"] == "a"
    monkeypatch.delenv("PHONECTL_AUDIT_ALERT_RULES", raising=False)
    assert load_rules(None) == [] and load_rules("") == []
    with pytest.raises(AlertRuleError) as e:
        load_rules(str(tmp_path / "nope.json"))
    assert e.value.code == "rules_not_found"
    with pytest.raises(AlertRuleError) as e:
        load_rules("{bad")
    assert e.value.code == "bad_rules"


def test_alert_evaluation_window_filters_and_cooldown(tmp_path: Path):
    st = AuditStore(tmp_path / "a.db")
    for ts in (1000.0, 1010.0, 1020.0):
        st.record(service="control", actor_type="anonymous", actor_id="", action="http.post",
                  target_id="/devices/x/tap", result="401", ts=ts)
    st.record(service="control", actor_type="anonymous", actor_id="", action="http.post",
              target_id="/devices/x/tap", result="200", ts=1025.0)
    # count 支持 since/until
    assert st.count(service="control", result="401", since=1000, until=1030) == 3
    assert st.count(service="control", result="401", since=1015, until=1030) == 1
    rules = validate_rules([{"name": "auth_fail", "service": "control", "result": "401", "threshold": 3,
                             "window_seconds": 300, "cooldown_seconds": 120},
                            {"name": "too_high", "service": "control", "result": "401", "threshold": 10,
                             "window_seconds": 300}])
    r1 = evaluate_alerts(st, rules, now=1100.0)
    assert len(r1["triggers"]) == 1 and r1["triggers"][0]["rule"] == "auth_fail"
    assert r1["triggers"][0]["count"] == 3 and r1["triggers"][0]["threshold"] == 3
    assert r1["suppressed"] == [] and st.get_alert_state("auth_fail") == 1100.0
    # 冷却期内：抑制
    r2 = evaluate_alerts(st, rules, now=1150.0)
    assert r2["triggers"] == [] and len(r2["suppressed"]) == 1 and r2["suppressed"][0]["rule"] == "auth_fail"
    assert r2["suppressed"][0]["cooldown_remaining"] == pytest.approx(70.0)
    # 冷却到期后再次触发（事件仍在窗口内）
    r3 = evaluate_alerts(st, rules, now=1230.0)
    assert [t["rule"] for t in r3["triggers"]] == ["auth_fail"]
    # 窗口滑出后不触发
    r4 = evaluate_alerts(st, rules, now=2000.0)
    assert r4["triggers"] == []
    # record=False 不读写冷却状态（即使刚在冷却期内也触发，且不更新 last_fired_at）
    st.set_alert_state("auth_fail", 1150.0)
    r5 = evaluate_alerts(st, rules, now=1160.0, record=False)
    assert [t["rule"] for t in r5["triggers"]] == ["auth_fail"] and st.get_alert_state("auth_fail") == 1150.0
    st.close()


def test_alert_dispatcher_and_http_auto_eval(tmp_path: Path, monkeypatch):
    calls: list[tuple[str, dict]] = []

    def fake_post(url, payload, timeout=3.0):
        calls.append((url, payload))
        return True, "HTTP 200"

    monkeypatch.setattr("services.audit.alerts._post_json", fake_post)
    trg = {"ok": True, "checked_at": 10.0, "triggers": [{"rule": "r", "triggered": True, "count": 3}], "suppressed": []}
    d1 = dispatch_alerts(trg, "http://hook.test/a")
    assert d1["sent"] == 1 and d1["failed"] == 0 and calls[0][0] == "http://hook.test/a"
    assert calls[0][1]["source"] == "phonectl-audit" and calls[0][1]["alerts"][0]["rule"] == "r"
    assert dispatch_alerts(trg, None)["sent"] == 0 and len(calls) == 1
    assert dispatch_alerts({**trg, "triggers": []}, "http://hook.test/a")["sent"] == 0 and len(calls) == 1
    monkeypatch.setattr("services.audit.alerts._post_json", lambda u, p, timeout=3.0: (False, "HTTP 500"))
    d2 = dispatch_alerts(trg, "http://hook.test/a")
    assert d2["sent"] == 0 and d2["failed"] == 1

    # HTTP 服务：写入事件后自动评估 + 触发 webhook + 冷却
    monkeypatch.setattr("services.audit.alerts._post_json", fake_post)
    calls.clear()
    rules = [{"name": "auth_fail", "service": "control", "result": "401", "threshold": 2,
              "window_seconds": 300, "cooldown_seconds": 300}]
    app = create_audit_app(admin_token="adm", db_path=str(tmp_path / "ha.db"),
                           alert_rules=rules, alert_webhook="http://hook.test/alert")
    c = TestClient(app)
    H = {"X-Audit-Admin-Token": "adm"}
    h = c.get("/health").json()
    assert h["alerts_enabled"] is True and h["alert_rules"] == 1 and h["alert_webhook_configured"] is True
    ev = {"service": "control", "actor_type": "anonymous", "action": "http.post", "target_id": "/x", "result": "401"}
    r1 = c.post("/events", headers=H, json=ev).json()
    assert "alerts" not in r1 and len(calls) == 0
    r2 = c.post("/events", headers=H, json=ev).json()
    assert r2.get("alerts") == ["auth_fail"] and len(calls) == 1
    assert calls[0][1]["alerts"][0]["rule"] == "auth_fail"
    # 冷却期内第三次不再触发
    r3 = c.post("/events", headers=H, json=ev).json()
    assert "alerts" not in r3 and len(calls) == 1
    # 非法规则创建即失败
    with pytest.raises(AlertRuleError):
        create_audit_app(admin_token="a", db_path=str(tmp_path / "bad.db"), alert_rules=[{"threshold": 1}])


# ---------------------------------------------------------------- CLI
def test_audit_cli_archive_and_alerts_check(tmp_path: Path, capsys, monkeypatch):
    monkeypatch.setenv("PHONECTL_DATA", str(tmp_path / "cfgdata"))
    monkeypatch.delenv("PHONECTL_AUDIT_ALERT_WEBHOOK", raising=False)
    db = tmp_path / "cli-audit.db"
    st = AuditStore(db)
    for ts in (100.0, 200.0, 300.0):
        st.record(service="control", actor_type="anonymous", actor_id="", action="http.post", target_id="/x", result="401", ts=ts)
    st.close()
    out = tmp_path / "arch"
    rc = cli_main(["audit", "archive", "--db", str(db), "--before-ts", "250", "--out-dir", str(out),
                   "--hmac-secret", "k1", "--key-id", "cli-k", "--prune", "--json"])
    assert rc == 0
    res = json.loads(capsys.readouterr().out)
    assert res["count"] == 2 and res["pruned"] == 2 and res["signature"]["alg"] == "hmac-sha256"
    v = verify_archive(res["archive"], hmac_secret="k1")
    assert v["ok"] and v["verified"]
    # 文本模式 + 缺参数
    rc = cli_main(["audit", "archive", "--db", str(db)])
    assert rc == 2 and "需要" in capsys.readouterr().err
    rc = cli_main(["audit", "archive", "--db", str(db), "--before-days", "3650", "--out-dir", str(out)])
    assert rc == 0 and "归档完成" in capsys.readouterr().out

    # alerts-check：当前 db 剩 1 条 401（ts=300），加 2 条新事件（now）触发阈值 2
    st = AuditStore(db)
    import time as _time
    now = _time.time()
    st.record(service="control", actor_type="anonymous", actor_id="", action="http.post", target_id="/x", result="401", ts=now - 1)
    st.record(service="control", actor_type="anonymous", actor_id="", action="http.post", target_id="/x", result="401", ts=now)
    st.close()
    posted: list[dict] = []
    monkeypatch.setattr("services.audit.alerts._post_json",
                        lambda url, payload, timeout=3.0: (posted.append(payload) or True, "HTTP 200"))
    rules = json.dumps([{"name": "auth_fail", "service": "control", "result": "401", "threshold": 2,
                         "window_seconds": 300, "cooldown_seconds": 120}])
    rc = cli_main(["audit", "alerts-check", "--db", str(db), "--rules", rules, "--webhook", "http://hook.test/x"])
    assert rc == 0
    outj = json.loads(capsys.readouterr().out)
    assert [t["rule"] for t in outj["triggers"]] == ["auth_fail"] and outj["delivery"]["sent"] == 1
    assert posted and posted[0]["alerts"][0]["rule"] == "auth_fail"
    # 再跑：冷却抑制
    rc = cli_main(["audit", "alerts-check", "--db", str(db), "--rules", rules])
    assert rc == 0
    outj2 = json.loads(capsys.readouterr().out)
    assert outj2["triggers"] == [] and outj2["suppressed"][0]["rule"] == "auth_fail"
    # --no-record 强制触发；坏规则返回 1
    rc = cli_main(["audit", "alerts-check", "--db", str(db), "--rules", rules, "--no-record"])
    assert rc == 0 and json.loads(capsys.readouterr().out)["triggers"][0]["rule"] == "auth_fail"
    rc = cli_main(["audit", "alerts-check", "--db", str(db), "--rules", "{bad"])
    assert rc == 1 and "bad_rules" in capsys.readouterr().err