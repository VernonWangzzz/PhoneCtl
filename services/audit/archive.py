"""审计日志归档与防篡改签名（JSONL + manifest 侧车文件）。

- 归档：按 `ts < cutoff` 取事件（id 升序）写成 JSONL，计算文件 sha256，写 `<file>.manifest.json`；
  `prune=True` 时在同一次调用中删除已归档行（按 id 批量 DELETE）。
- 签名：优先 Ed25519（私钥 PEM 路径，`cryptography`），其次 HMAC-SHA256（共享密钥），都未配置则 `alg=none`
  （`verify_archive` 会返回 `verified=False`，如实反映未签名）。
- 签名对象：manifest 去掉 `signature` 字段后的规范化 JSON（`sort_keys=True, separators=(",", ":"), ensure_ascii=False`，UTF-8）。
- 校验：`verify_archive` 重新计算文件 sha256 并验签；篡改任一字节或 manifest 字段都会失败。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from pathlib import Path
from typing import Any, Iterator

ARCHIVE_FORMAT = "phonectl-audit-archive"
ARCHIVE_VERSION = 1


class ArchiveError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _canonical(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _sign(core: dict[str, Any], *, sign_key_path: str | Path | None = None,
          hmac_secret: str | None = None, key_id: str = "") -> dict[str, Any]:
    payload = _canonical(core)
    if sign_key_path:
        try:
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        except Exception as exc:  # noqa: BLE001
            raise ArchiveError("signing_unavailable", f"缺少 cryptography，无法 Ed25519 签名: {exc}") from exc
        kp = Path(sign_key_path).expanduser()
        if not kp.is_file():
            raise ArchiveError("sign_key_not_found", f"签名私钥不存在: {kp}")
        try:
            priv = serialization.load_pem_private_key(kp.read_bytes(), password=None)
        except Exception as exc:  # noqa: BLE001
            raise ArchiveError("bad_sign_key", f"加载 Ed25519 私钥失败: {exc}") from exc
        if not isinstance(priv, Ed25519PrivateKey):
            raise ArchiveError("bad_sign_key", "签名私钥必须是 Ed25519")
        pub_raw = priv.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        fp = hashlib.sha256(pub_raw).hexdigest()[:16]
        return {"alg": "ed25519", "value": priv.sign(payload).hex(), "key_id": key_id or f"ed25519:{fp}"}
    if hmac_secret:
        val = hmac.new(str(hmac_secret).encode("utf-8"), payload, hashlib.sha256).hexdigest()
        return {"alg": "hmac-sha256", "value": val, "key_id": key_id or "hmac"}
    return {"alg": "none", "value": "", "key_id": key_id or ""}


def export_archive(store: Any, before_ts: float, out_dir: str | Path, *,
                   hmac_secret: str | None = None, sign_key_path: str | Path | None = None,
                   key_id: str = "", prune: bool = False, limit: int = 50000) -> dict[str, Any]:
    """导出 ts < before_ts 的审计事件为 JSONL+manifest；prune=True 导出成功后删除这些行。"""
    rows = store.select_for_archive(float(before_ts), limit=limit)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    base = f"audit-archive-{time.strftime('%Y%m%d-%H%M%S')}"
    name = base + ".jsonl"
    path = out / name
    n = 1
    while path.exists():
        name = f"{base}-{n}.jsonl"
        path = out / name
        n += 1
    body = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows).encode("utf-8")
    path.write_bytes(body)
    sha = hashlib.sha256(body).hexdigest()
    core: dict[str, Any] = {
        "format": ARCHIVE_FORMAT,
        "version": ARCHIVE_VERSION,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "before_ts": float(before_ts),
        "file": name,
        "count": len(rows),
        "bytes": len(body),
        "sha256": sha,
        "first_id": rows[0]["id"] if rows else None,
        "last_id": rows[-1]["id"] if rows else None,
        "min_ts": min(r["ts"] for r in rows) if rows else None,
        "max_ts": max(r["ts"] for r in rows) if rows else None,
    }
    sig = _sign(core, sign_key_path=sign_key_path, hmac_secret=hmac_secret, key_id=key_id)
    manifest = dict(core)
    manifest["signature"] = sig
    mpath = out / (name + ".manifest.json")
    mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    pruned = 0
    if prune and rows:
        pruned = store.delete_ids([r["id"] for r in rows])
    return {
        "ok": True,
        "archive": str(path),
        "manifest": str(mpath),
        "count": len(rows),
        "bytes": len(body),
        "sha256": sha,
        "signature": sig,
        "pruned": pruned,
        "truncated": len(rows) >= int(limit),
        "before_ts": float(before_ts),
    }


def verify_archive(archive_path: str | Path, *, hmac_secret: str | None = None,
                   pub_key_path: str | Path | None = None,
                   manifest_path: str | Path | None = None) -> dict[str, Any]:
    """校验归档文件 sha256 与 manifest 签名；返回 {ok, sha256_ok, signature_ok, verified, ...}。"""
    p = Path(archive_path)
    mp = Path(manifest_path) if manifest_path else p.with_name(p.name + ".manifest.json")
    if not p.is_file():
        raise ArchiveError("archive_not_found", f"归档文件不存在: {p}")
    if not mp.is_file():
        raise ArchiveError("manifest_not_found", f"缺少 manifest: {mp}")
    try:
        manifest = json.loads(mp.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ArchiveError("bad_manifest", f"manifest 非法: {exc}") from exc
    if not isinstance(manifest, dict) or manifest.get("format") != ARCHIVE_FORMAT:
        raise ArchiveError("bad_manifest", "manifest format 不匹配")
    if manifest.get("version") != ARCHIVE_VERSION:
        raise ArchiveError("bad_manifest", f"不支持的归档版本: {manifest.get('version')}")
    data = p.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    sha_ok = hmac.compare_digest(sha, str(manifest.get("sha256") or ""))
    lines = [x for x in data.decode("utf-8", "replace").splitlines() if x.strip()]
    count_ok = len(lines) == int(manifest.get("count", -1))
    name_ok = p.name == str(manifest.get("file") or "")
    core = {k: v for k, v in manifest.items() if k != "signature"}
    sig = manifest.get("signature") or {"alg": "none"}
    alg = str(sig.get("alg") or "none")
    sig_ok = True
    verified = False
    detail = ""
    if alg == "none":
        detail = "unsigned"
    elif alg == "hmac-sha256":
        if not hmac_secret:
            raise ArchiveError("verify_key_missing", "归档使用 HMAC 签名，需要提供 hmac_secret")
        expected = hmac.new(str(hmac_secret).encode("utf-8"), _canonical(core), hashlib.sha256).hexdigest()
        sig_ok = hmac.compare_digest(expected, str(sig.get("value") or ""))
        verified = True
    elif alg == "ed25519":
        if not pub_key_path:
            raise ArchiveError("verify_key_missing", "归档使用 Ed25519 签名，需要提供公钥 PEM 路径")
        try:
            from cryptography.exceptions import InvalidSignature
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        except Exception as exc:  # noqa: BLE001
            raise ArchiveError("verify_unavailable", f"缺少 cryptography，无法验证 Ed25519 签名: {exc}") from exc
        kp = Path(pub_key_path).expanduser()
        if not kp.is_file():
            raise ArchiveError("pub_key_not_found", f"公钥不存在: {kp}")
        pub = serialization.load_pem_public_key(kp.read_bytes())
        if not isinstance(pub, Ed25519PublicKey):
            raise ArchiveError("bad_pub_key", "公钥必须是 Ed25519")
        try:
            pub.verify(bytes.fromhex(str(sig.get("value") or "")), _canonical(core))
            sig_ok = True
        except InvalidSignature:
            sig_ok = False
        except ValueError:
            sig_ok = False
        verified = True
    else:
        raise ArchiveError("unknown_alg", f"未知签名算法: {alg}")
    ok = bool(sha_ok and sig_ok and count_ok and name_ok)
    return {
        "ok": ok,
        "sha256_ok": bool(sha_ok),
        "count_ok": bool(count_ok),
        "name_ok": bool(name_ok),
        "signature_ok": bool(sig_ok),
        "signature_alg": alg,
        "verified": bool(verified),
        "detail": detail,
        "count": len(lines),
        "sha256": sha,
        "manifest": str(mp),
    }


def iter_archive_events(archive_path: str | Path) -> Iterator[dict[str, Any]]:
    """逐行读取归档事件（JSONL）。"""
    p = Path(archive_path)
    with p.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                yield json.loads(line)
