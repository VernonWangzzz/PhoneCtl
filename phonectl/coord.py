"""Redis 协调原语（零第三方依赖的极简 RESP 客户端 + leader 锁）。

用途（多 worker / 多进程部署的基础件，2026-12-23）：
- `phonectl schedule-start` 多实例时用 `LeaderLock` 选主，只有 leader 运行 APScheduler，避免定时任务重复触发；
- 也供需要「跨进程/跨机单活」的外部脚本复用。

限制（如实）：
- 只实现所需的 RESP 子集（SELECT/AUTH/PING/GET/SET/DEL/EVAL/PEXPIRE/PX），不是完整 Redis 客户端；
- 仅支持 `redis://[:password@]host:port[/db]`（不支持 TLS/redis+sentinel/cluster/ACL username）；
- 每条命令新建连接（无连接池），仅用于低频协调（秒级），不要拿它做高频缓存；
- 未做自动重连重试：网络错误直接抛 `RedisError`，调用方按 tick 容错（leader 失败会降级等待重新选主）。
"""
from __future__ import annotations

import os
import socket
import time
import urllib.parse
import uuid
from typing import Any


class RedisError(RuntimeError):
    pass


def _encode(args: tuple[Any, ...]) -> bytes:
    out = [f"*{len(args)}\r\n".encode()]
    for a in args:
        if isinstance(a, bytes):
            b = a
        else:
            b = str(a).encode("utf-8")
        out.append(f"${len(b)}\r\n".encode() + b + b"\r\n")
    return b"".join(out)


class RedisClient:
    """极简 RESP2 客户端（短连接，每命令一次请求/响应）。"""

    def __init__(self, host: str = "127.0.0.1", port: int = 6379, db: int = 0,
                 password: str = "", timeout: float = 3.0):
        self.host = host
        self.port = int(port)
        self.db = int(db)
        self.password = password or ""
        self.timeout = float(timeout)

    @classmethod
    def from_url(cls, url: str, timeout: float = 3.0) -> "RedisClient":
        u = urllib.parse.urlparse(url)
        if u.scheme not in ("redis", "rediss"):
            raise RedisError(f"不支持的 URL scheme: {u.scheme}（仅 redis://）")
        if u.scheme == "rediss":
            raise RedisError("不支持 rediss TLS（仅 redis://）")
        if not u.hostname:
            raise RedisError(f"缺少 host: {url!r}")
        db = 0
        if u.path and u.path.strip("/"):
            try:
                db = int(u.path.strip("/"))
            except ValueError as exc:
                raise RedisError(f"db 必须是整数: {u.path}") from exc
        pwd = urllib.parse.unquote(u.password or "")
        return cls(u.hostname, u.port or 6379, db=db, password=pwd, timeout=timeout)

    def _connect(self) -> socket.socket:
        s = socket.create_connection((self.host, self.port), timeout=self.timeout)
        return s

    def _readline(self, f: Any) -> bytes:
        line = f.readline()
        if not line:
            raise RedisError("连接被对端关闭")
        return line.rstrip(b"\r\n")

    def _read_reply(self, f: Any) -> Any:
        line = self._readline(f)
        if not line:
            raise RedisError("空响应")
        typ = line[:1]
        body = line[1:]
        if typ == b"+":
            return body.decode("utf-8", "replace")
        if typ == b"-":
            raise RedisError(body.decode("utf-8", "replace"))
        if typ == b":":
            return int(body)
        if typ == b"$":
            n = int(body)
            if n < 0:
                return None
            data = f.read(n + 2)
            return data[:-2].decode("utf-8", "replace")
        if typ == b"*":
            n = int(body)
            if n < 0:
                return None
            return [self._read_reply(f) for _ in range(n)]
        raise RedisError(f"未知 RESP 类型: {line[:20]!r}")

    def command(self, *args: Any) -> Any:
        s: socket.socket | None = None
        try:
            s = self._connect()
            f = s.makefile("rb")
            wf = s.makefile("wb")
            if self.password:
                wf.write(_encode(("AUTH", self.password))); wf.flush()
                self._read_reply(f)
            if self.db:
                wf.write(_encode(("SELECT", self.db))); wf.flush()
                self._read_reply(f)
            wf.write(_encode(args)); wf.flush()
            return self._read_reply(f)
        except RedisError:
            raise
        except OSError as exc:
            raise RedisError(f"Redis {self.host}:{self.port} 连接失败: {exc}") from exc
        finally:
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass

    # ---- 便捷方法 ----
    def ping(self) -> bool:
        return self.command("PING") == "PONG"

    def get(self, key: str) -> str | None:
        return self.command("GET", key)

    def set(self, key: str, value: str, *, px: int | None = None, nx: bool = False) -> bool:
        args: list[Any] = ["SET", key, value]
        if px is not None:
            args += ["PX", int(px)]
        if nx:
            args.append("NX")
        return self.command(*args) == "OK"

    def delete(self, key: str) -> int:
        return int(self.command("DEL", key))


_RENEW_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('PEXPIRE', KEYS[1], ARGV[2])
else
  return 0
end
"""

_RELEASE_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
else
  return 0
end
"""


class LeaderLock:
    """Redis 租约式 leader 锁（SET NX PX + Lua 校验持有者续期/释放）。"""

    def __init__(self, client: RedisClient, key: str, *, ttl_ms: int = 15000, member: str | None = None):
        self.client = client
        self.key = key
        self.ttl_ms = max(100, int(ttl_ms))
        self.member = member or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"

    def acquire(self) -> bool:
        return bool(self.client.set(self.key, self.member, px=self.ttl_ms, nx=True))

    def renew(self) -> bool:
        return int(self.client.command("EVAL", _RENEW_LUA, 1, self.key, self.member, self.ttl_ms) or 0) == 1

    def release(self) -> bool:
        return int(self.client.command("EVAL", _RELEASE_LUA, 1, self.key, self.member) or 0) == 1

    def holder(self) -> str | None:
        return self.client.get(self.key)

    def is_leader(self) -> bool:
        return self.holder() == self.member


def redis_from_env(url: str | None = None, *, timeout: float = 3.0) -> RedisClient | None:
    raw = (url if url is not None else os.environ.get("PHONECTL_REDIS_URL", "")).strip()
    if not raw:
        return None
    return RedisClient.from_url(raw, timeout=timeout)


def scheduler_leader_lock(url: str | None = None, *, ttl_ms: int | None = None) -> LeaderLock | None:
    """按环境变量构建调度器 leader 锁；未配置 PHONECTL_REDIS_URL 返回 None。"""
    client = redis_from_env(url)
    if client is None:
        return None
    if ttl_ms is None:
        ttl_ms = int(os.environ.get("PHONECTL_SCHEDULER_LEADER_TTL_MS", "15000"))
    return LeaderLock(client, "phonectl:scheduler:leader", ttl_ms=ttl_ms)


def now_ms() -> int:
    return int(time.time() * 1000)
