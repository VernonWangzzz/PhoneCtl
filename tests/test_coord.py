"""tests/test_coord.py — Redis 协调（极简 RESP 客户端 + LeaderLock）+ 调度器 leader 监管 + 队列跨连接原子领取。"""
from __future__ import annotations

import socket
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from phonectl.agents.queue import TaskQueue
from phonectl.cli import main as cli_main
from phonectl.coord import LeaderLock, RedisClient, RedisError, scheduler_leader_lock
from phonectl.config import Config
from phonectl.scheduler.leader import SchedulerSupervisor


# ---------------------------------------------------------------- 极简假 Redis（RESP2 子集）
def _bulk(s: str | None) -> bytes:
    if s is None:
        return b"$-1\r\n"
    b = s.encode("utf-8")
    return f"${len(b)}\r\n".encode() + b + b"\r\n"


class _FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, list[Any]] = {}  # key -> [value, expire_at_ms or None]
        self.cmds: list[tuple] = []
        self.lock = threading.Lock()
        self.stop = False
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._accept, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.stop = True
        try:
            self.sock.close()
        except OSError:
            pass

    def _accept(self) -> None:
        while not self.stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                break
            threading.Thread(target=self._client, args=(conn,), daemon=True).start()

    def _purge(self, key: str, now_ms: float) -> None:
        item = self.data.get(key)
        if item and item[1] is not None and item[1] <= now_ms:
            self.data.pop(key, None)

    def _client(self, conn: socket.socket) -> None:
        f = conn.makefile("rb")
        wf = conn.makefile("wb")
        try:
            while True:
                line = f.readline()
                if not line:
                    break
                if line.strip() == b"*0":
                    continue
                if not line.startswith(b"*"):
                    break
                n = int(line[1:].strip())
                args: list[str] = []
                ok = True
                for _ in range(n):
                    hdr = f.readline()
                    if not hdr.startswith(b"$"):
                        ok = False
                        break
                    ln = int(hdr[1:].strip())
                    body = f.read(ln + 2)[:-2]
                    args.append(body.decode("utf-8"))
                if not ok:
                    break
                with self.lock:
                    reply = self._handle(args)
                    self.cmds.append(tuple(args))
                wf.write(reply); wf.flush()
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _handle(self, args: list[str]) -> bytes:
        now_ms = time.time() * 1000.0
        cmd = args[0].upper()
        if cmd == "PING":
            return b"+PONG\r\n"
        if cmd in ("AUTH", "SELECT"):
            return b"+OK\r\n"
        if cmd == "GET":
            if len(args) < 2:
                return b"$-1\r\n"
            self._purge(args[1], now_ms)
            item = self.data.get(args[1])
            return _bulk(item[0] if item else None)
        if cmd == "SET":
            key, val = args[1], args[2]
            px = None
            nx = False
            rest = args[3:]
            i = 0
            while i < len(rest):
                tok = rest[i].upper()
                if tok == "PX" and i + 1 < len(rest):
                    px = int(rest[i + 1]); i += 2
                elif tok == "NX":
                    nx = True; i += 1
                else:
                    i += 1
            self._purge(key, now_ms)
            if nx and key in self.data:
                return b"$-1\r\n"
            self.data[key] = [val, (now_ms + px) if px else None]
            return b"+OK\r\n"
        if cmd == "DEL":
            if len(args) < 2:
                return b":0\r\n"
            self._purge(args[1], now_ms)
            return b":1\r\n" if self.data.pop(args[1], None) is not None else b":0\r\n"
        if cmd == "PEXPIRE":
            key, ms = args[1], int(args[2])
            self._purge(key, now_ms)
            item = self.data.get(key)
            if not item:
                return b":0\r\n"
            item[1] = now_ms + ms
            return b":1\r\n"
        if cmd == "EVAL":
            script = args[1]
            key = args[3] if len(args) > 3 else ""
            self._purge(key, now_ms)
            item = self.data.get(key)
            if "PEXPIRE" in script:
                member = args[4] if len(args) > 4 else ""
                ttl = args[5] if len(args) > 5 else "0"
                if item and item[0] == member:
                    item[1] = now_ms + int(ttl)
                    return b":1\r\n"
                return b":0\r\n"
            if "DEL" in script:
                member = args[4] if len(args) > 4 else ""
                if item and item[0] == member:
                    self.data.pop(key, None)
                    return b":1\r\n"
                return b":0\r\n"
            return b":0\r\n"
        return b"-ERR unknown command\r\n"


@pytest.fixture
def fake_redis():
    srv = _FakeRedis()
    yield srv
    srv.close()


# ---------------------------------------------------------------- 客户端 / URL
def test_redis_url_parsing_and_errors():
    c = RedisClient.from_url("redis://:s3cret@10.0.0.5:6399/2", timeout=1.5)
    assert (c.host, c.port, c.db, c.password, c.timeout) == ("10.0.0.5", 6399, 2, "s3cret", 1.5)
    c2 = RedisClient.from_url("redis://127.0.0.1:6379")
    assert (c2.host, c2.port, c2.db, c2.password) == ("127.0.0.1", 6379, 0, "")
    for bad in ("http://x", "rediss://x:6379", "redis:///3", "redis://127.0.0.1:6379/abc"):
        with pytest.raises(RedisError):
            RedisClient.from_url(bad)


def test_redis_client_commands_against_fake_server(fake_redis: _FakeRedis):
    c = RedisClient("127.0.0.1", fake_redis.port, password="pw", db=3, timeout=2)
    assert c.ping() is True
    assert c.get("k") is None
    assert c.set("k", "v") is True
    assert c.get("k") == "v"
    assert c.set("k", "v2", nx=True) is False
    assert c.get("k") == "v"
    assert c.set("k2", "v", px=120) is True
    assert c.get("k2") == "v"
    time.sleep(0.2)
    assert c.get("k2") is None
    assert c.delete("k") == 1 and c.delete("k") == 0
    # 认证与 SELECT 命令被发送
    assert ("AUTH", "pw") in fake_redis.cmds and ("SELECT", "3") in fake_redis.cmds
    # 连不上 → RedisError
    bad = RedisClient("127.0.0.1", 1, timeout=0.5)
    with pytest.raises(RedisError):
        bad.ping()


def test_leader_lock_mutual_exclusion_renew_release_and_expiry(fake_redis: _FakeRedis):
    c1 = RedisClient("127.0.0.1", fake_redis.port)
    c2 = RedisClient("127.0.0.1", fake_redis.port)
    l1 = LeaderLock(c1, "lock:demo", ttl_ms=300, member="m1")
    l2 = LeaderLock(c2, "lock:demo", ttl_ms=300, member="m2")
    assert l1.acquire() is True
    assert l1.is_leader() is True and l1.holder() == "m1"
    assert l2.acquire() is False and l2.is_leader() is False
    assert l2.renew() is False and l2.release() is False  # 不是持有者不能续/删
    assert l1.holder() == "m1"
    assert l1.renew() is True
    assert l1.release() is True
    assert l1.renew() is False and l1.holder() is None
    # 过期后别的实例可接管
    l1.ttl_ms = 150
    assert l1.acquire() is True
    time.sleep(0.25)
    assert l2.acquire() is True and l1.is_leader() is False


def test_scheduler_leader_lock_from_env(monkeypatch):
    monkeypatch.delenv("PHONECTL_REDIS_URL", raising=False)
    assert scheduler_leader_lock() is None
    monkeypatch.setenv("PHONECTL_REDIS_URL", "redis://127.0.0.1:6399")
    monkeypatch.setenv("PHONECTL_SCHEDULER_LEADER_TTL_MS", "2500")
    lock = scheduler_leader_lock()
    assert lock is not None and lock.key == "phonectl:scheduler:leader" and lock.ttl_ms == 2500
    monkeypatch.setenv("PHONECTL_REDIS_URL", "https://bad")
    with pytest.raises(RedisError):
        scheduler_leader_lock()


# ---------------------------------------------------------------- SchedulerSupervisor
class _FakeSvc:
    def __init__(self) -> None:
        self.started = 0
        self.shutdowns = 0

    def start(self) -> None:
        self.started += 1

    def shutdown(self) -> None:
        self.shutdowns += 1


class _SeqLock:
    def __init__(self, acq: list[Any], renew: list[Any]):
        self.acq = list(acq)
        self.ren = list(renew)
        self.released = 0

    def acquire(self) -> bool:
        v = self.acq.pop(0)
        if isinstance(v, Exception):
            raise v
        return bool(v)

    def renew(self) -> bool:
        v = self.ren.pop(0)
        if isinstance(v, Exception):
            raise v
        return bool(v)

    def release(self) -> bool:
        self.released += 1
        return True


def test_scheduler_supervisor_without_lock_and_fake_lock(tmp_path: Path):
    cfg = Config(data_root=tmp_path, templates_dir=tmp_path, profiles_dir=tmp_path)
    svcs: list[_FakeSvc] = []

    def factory() -> _FakeSvc:
        s = _FakeSvc()
        svcs.append(s)
        return s

    sup = SchedulerSupervisor(cfg, lock=None, svc_factory=factory)
    assert sup.tick() == "promoted" and sup.is_leader
    assert sup.tick() == "renewed"
    assert len(svcs) == 1 and svcs[0].started == 1
    sup.shutdown()
    assert svcs[0].shutdowns == 1 and not sup.is_leader

    # 有锁：follower → promoted → renewed → demoted → 重新 promoted
    lock = _SeqLock([False, True, RuntimeError("redis down"), True], [True, Exception("boom")])
    svcs.clear()
    sup2 = SchedulerSupervisor(cfg, lock=lock, svc_factory=factory)
    assert sup2.tick() == "follower" and not sup2.is_leader
    assert sup2.tick() == "promoted" and sup2.is_leader
    assert sup2.tick() == "renewed"
    assert sup2.tick() == "demoted" and not sup2.is_leader and svcs[0].shutdowns == 1
    assert sup2.tick() == "follower"  # acquire 抛异常按 follower
    assert sup2.tick() == "promoted" and len(svcs) == 2 and svcs[1].started == 1
    sup2.shutdown()
    assert svcs[1].shutdowns == 1 and lock.released == 1


def test_scheduler_two_supervisors_via_fake_redis_failover(tmp_path: Path, fake_redis: _FakeRedis):
    cfg1 = Config(data_root=tmp_path / "n1", templates_dir=tmp_path, profiles_dir=tmp_path)
    cfg2 = Config(data_root=tmp_path / "n2", templates_dir=tmp_path, profiles_dir=tmp_path)
    client = RedisClient("127.0.0.1", fake_redis.port)
    lock1 = LeaderLock(client, "sched:leader", ttl_ms=800, member="node-1")
    lock2 = LeaderLock(client, "sched:leader", ttl_ms=800, member="node-2")
    s1 = SchedulerSupervisor(cfg1, lock=lock1, svc_factory=_FakeSvc)
    s2 = SchedulerSupervisor(cfg2, lock=lock2, svc_factory=_FakeSvc)
    assert s1.tick() == "promoted" and s2.tick() == "follower"
    assert s2.tick() == "follower" and s1.tick() == "renewed"
    # node-1 退出释放锁 → node-2 下一 tick 接管
    s1.shutdown()
    assert s2.tick() == "promoted" and s2.is_leader
    s2.shutdown()
    # 不释放而直接宕机：TTL 过期后另一实例接管
    lock3 = LeaderLock(client, "sched:leader", ttl_ms=150, member="node-3")
    assert lock3.acquire() is True
    s3 = SchedulerSupervisor(cfg1, lock=lock2, svc_factory=_FakeSvc)
    assert s3.tick() == "follower"
    time.sleep(0.25)
    assert s3.tick() == "promoted"
    s3.shutdown()


def test_cli_schedule_start_rejects_bad_redis_url(tmp_path: Path, capsys, monkeypatch):
    monkeypatch.setenv("PHONECTL_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("PHONECTL_REDIS_URL", "http://bad-url")
    rc = cli_main(["schedule-start"])
    assert rc == 2
    err = capsys.readouterr().err
    assert "不支持的 URL scheme" in err


# ---------------------------------------------------------------- 队列跨连接原子领取（多 worker 基础）
def test_queue_claim_next_atomic_across_connections(tmp_path: Path):
    db = tmp_path / "shared-queue.db"
    q_setup = TaskQueue(db)
    for i in range(30):
        q_setup.enqueue(method=f"m{i}", agent_id="a1")
    q_setup.close()

    claimed: list[str] = []
    lock = threading.Lock()
    errors: list[Exception] = []

    def worker() -> None:
        q = TaskQueue(db)
        try:
            while True:
                t = q.claim_next()
                if t is None:
                    break
                with lock:
                    claimed.append(t["id"])
        except Exception as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)
        finally:
            q.close()

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors
    assert len(claimed) == 30 and len(set(claimed)) == 30  # 无一任务被重复领取
    q_check = TaskQueue(db)
    assert q_check.stats()["running"] == 30 and q_check.stats()["pending"] == 0
    q_check.close()
