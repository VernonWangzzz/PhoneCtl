"""tests/pg_util.py — 真实 Postgres 测试的 schema 隔离辅助。"""
from __future__ import annotations

import uuid
from contextlib import contextmanager
from typing import Iterator


@contextmanager
def isolated_schema(dsn: str) -> Iterator[tuple[str, str]]:
    """创建唯一 schema 并返回 (schema, 带 search_path 的 DSN)；退出 drop schema cascade。"""
    import psycopg

    schema = f"t_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(dsn) as admin:
        admin.execute(f'CREATE SCHEMA "{schema}"')
        admin.commit()
    sep = "&" if "?" in dsn else "?"
    scoped = f"{dsn}{sep}options=-csearch_path%3D{schema}"
    try:
        yield schema, scoped
    finally:
        with psycopg.connect(dsn) as admin:
            admin.execute("SET lock_timeout = '5s'")
            admin.execute(f'DROP SCHEMA "{schema}" CASCADE')
            admin.commit()
