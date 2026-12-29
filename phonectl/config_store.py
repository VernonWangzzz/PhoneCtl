"""多副本配置共享存储（Postgres config_files 表；仅集群模式启用）。

namespace 建议：
- "flows"    path = "master" | "tenant:<tid>" | "path:<自定义绝对路径>"
- "groups"   path = "master" | "tenant:<tid>"
- "profiles" path = 文件名（如 "demo.json"）

SQLite 单机不使用本模块（沿用本地 files）。
"""
from __future__ import annotations

import json
import time
from typing import Any

from phonectl.db import Database

SCHEMA = """
CREATE TABLE IF NOT EXISTS config_files (
  namespace TEXT NOT NULL,
  path TEXT NOT NULL,
  content TEXT NOT NULL,
  updated_at DOUBLE PRECISION NOT NULL,
  PRIMARY KEY (namespace, path)
)
"""


class ConfigStore:
    def __init__(self, db: Database):
        self.db = db
        self.db.init_schema(SCHEMA)

    def get(self, namespace: str, path: str) -> str | None:
        row = self.db.query_one(
            "SELECT content FROM config_files WHERE namespace=? AND path=?", (str(namespace), str(path)))
        return str(row["content"]) if row else None

    def get_json(self, namespace: str, path: str, default: Any = None) -> Any:
        raw = self.get(namespace, path)
        if raw is None:
            return default
        try:
            return json.loads(raw)
        except Exception:  # noqa: BLE001
            return default

    def put(self, namespace: str, path: str, text: str) -> None:
        self.db.execute(
            "INSERT INTO config_files (namespace, path, content, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(namespace, path) DO UPDATE SET content=excluded.content, "
            "updated_at=excluded.updated_at",
            (str(namespace), str(path), str(text), time.time()))

    def put_json(self, namespace: str, path: str, value: Any) -> None:
        self.put(namespace, path, json.dumps(value, ensure_ascii=False, indent=2))

    def delete(self, namespace: str, path: str) -> bool:
        return self.db.execute("DELETE FROM config_files WHERE namespace=? AND path=?",
                               (str(namespace), str(path))) > 0

    def list_prefix(self, namespace: str, prefix: str = "") -> list[str]:
        rows = self.db.query(
            "SELECT path FROM config_files WHERE namespace=? AND path LIKE ? ORDER BY path",
            (str(namespace), f"{prefix}%"))
        return [str(r["path"]) for r in rows]
