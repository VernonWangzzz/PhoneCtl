"""tests/test_agent_web.py — Agent 会话页启动器（phonectl agent-web / phonectl/agent_web.py）。

覆盖：node 版本门槛（dsh engines ^24.22.3 || >=26.13.1）、patch 渲染与插件 insert、
patch 文件 0600、dsh 参数、随包 dsh 定位（PHONECTL_DSH_DIR）、run() 读入口 URL 写 agent-url.txt + 收尾清理。
"""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from phonectl import agent_web as aw

TPL = """# tpl
- id: mcp-manager
  config:
    url: __MCP_URL__
    headers:
      X-PhoneCtl-Token: __PHONECTL_TOKEN__
- id: workspace-controller
  config:
    documentsDirectory: __WORKSPACE_ROOT__
- id: agent-preset-registry
  config:
    skills: __SKILLS_DIR__
"""


class Cfg:
    def __init__(self, root: Path, token: str = "tok-123"):
        self.data_root = root
        self.profiles_dir = root / "profiles"
        self.templates_dir = root / "templates"
        self.token = token
        self.mcp_port = 18841


def _cfg_with_template(tmp_path: Path) -> Cfg:
    cfg = Cfg(tmp_path / "data")
    tpl = cfg.profiles_dir / "agent-web" / "phone-ctl.patch.yml.tpl"
    tpl.parent.mkdir(parents=True, exist_ok=True)
    tpl.write_text(TPL, encoding="utf-8")
    return cfg


def test_node_version_ok_matrix():
    assert aw.node_version_ok("24.22.3") is True
    assert aw.node_version_ok("v24.22.3") is True
    assert aw.node_version_ok("24.22.2") is False
    assert aw.node_version_ok("24.21.9") is False
    assert aw.node_version_ok("26.13.1") is True
    assert aw.node_version_ok("26.13.0") is False
    assert aw.node_version_ok("27.0.0") is True
    assert aw.node_version_ok("22.19.0") is False
    assert aw.node_version_ok("") is False
    assert aw.node_version_ok("24.22") is False


def test_render_patch_and_plugin_insert():
    text = aw.render_patch(TPL, token="tkn", mcp_url="http://127.0.0.1:8841/mcp",
                           workspace_root="/w", skills_dir="/s", with_plugin=False)
    assert "__PHONECTL_TOKEN__" not in text and "__MCP_URL__" not in text
    assert "__WORKSPACE_ROOT__" not in text and "__SKILLS_DIR__" not in text
    assert "X-PhoneCtl-Token: tkn" in text and "http://127.0.0.1:8841/mcp" in text
    assert "ui-phone-ctl" not in text
    with_plugin = aw.render_patch(TPL, token="tkn", mcp_url="u", workspace_root="/w",
                                  skills_dir="/s", with_plugin=True)
    assert "- insert:" in with_plugin and "@deepseek-ai/dsh-client-ui-phone-ctl" in with_plugin
    assert with_plugin.index("ui-phone-ctl") > with_plugin.index("agent-preset-registry")


def test_write_patch_0600_and_plugin_detection(tmp_path: Path):
    cfg = _cfg_with_template(tmp_path)
    dsh_root = tmp_path / "dsh"
    plugin = dsh_root / "node_modules" / "@deepseek-ai" / "dsh-client-ui-phone-ctl" / "lib"
    plugin.mkdir(parents=True)
    (plugin / "client.js").write_text("//", encoding="utf-8")
    chat = cfg.data_root / "chat"
    p = aw.write_patch(cfg, dsh_root=dsh_root, chat_dir=chat, mcp_url="http://127.0.0.1:8841/mcp",
                       workspace_root=chat / "workspace-root", skills_dir=cfg.profiles_dir / "skills")
    assert p.is_file()
    if sys.platform != "win32":
        assert p.stat().st_mode & 0o777 == 0o600
        assert stat.S_IMODE(chat.stat().st_mode) == 0o700
    t = p.read_text(encoding="utf-8")
    assert "X-PhoneCtl-Token: tok-123" in t and "ui-phone-ctl" in t
    # 没有插件时不写 insert（例如上游 stock 运行）
    dsh_root2 = tmp_path / "dsh2"
    dsh_root2.mkdir()
    p2 = aw.write_patch(cfg, dsh_root=dsh_root2, chat_dir=chat, mcp_url="m",
                        workspace_root=chat / "w", skills_dir=chat / "s")
    assert "insert" not in p2.read_text(encoding="utf-8")


def test_write_patch_reads_token_file_when_cfg_token_empty(tmp_path: Path):
    cfg = _cfg_with_template(tmp_path)
    cfg.token = ""
    cfg.data_root.mkdir(parents=True, exist_ok=True)
    (cfg.data_root / "token").write_text("file-tok\n", encoding="utf-8")
    dsh_root = tmp_path / "d"; dsh_root.mkdir()
    p = aw.write_patch(cfg, dsh_root=dsh_root, chat_dir=cfg.data_root / "chat", mcp_url="m",
                       workspace_root=cfg.data_root / "w", skills_dir=cfg.data_root / "s")
    assert "X-PhoneCtl-Token: file-tok" in p.read_text(encoding="utf-8")


def test_dsh_argv():
    argv = aw.dsh_argv("/bin/node", Path("/d/lib/bin.js"), Path("/p.yml"), 8830)
    assert argv[0] == "/bin/node" and argv[1].endswith("bin.js")
    assert argv[argv.index("--profile") + 1] == "web"
    assert argv[argv.index("--patch") + 1] == str(Path("/p.yml"))
    assert "--no-open" in argv and argv[argv.index("--port") + 1] == "8830"
    argv2 = aw.dsh_argv("/n", Path("/b.js"), Path("/p"), 9000, public_url="https://x/",
                        trusted_hosts=["a.example", "b.example"])
    assert argv2[-3:] == ["--trusted-host", "b.example"] or "--trusted-host" in argv2
    assert "https://x/" in argv2 and argv2.count("--trusted-host") == 2


def test_find_dsh_prefers_env(tmp_path: Path, monkeypatch):
    root = tmp_path / "bundled-dsh"
    binjs = root / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js"
    binjs.parent.mkdir(parents=True)
    binjs.write_text("//", encoding="utf-8")
    monkeypatch.setenv("PHONECTL_DSH_DIR", str(root))
    got_bin, got_root = aw.find_dsh()
    assert got_bin == binjs and got_root == root


def test_find_dsh_repo_fallback(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("PHONECTL_DSH_DIR", raising=False)
    repo = tmp_path / "repo"
    (repo / "phonectl").mkdir(parents=True)
    (repo / "phonectl" / "cli.py").write_text("", encoding="utf-8")
    binjs = repo / "third_party" / "dsh" / "apps" / "cli" / "lib" / "bin.js"
    binjs.parent.mkdir(parents=True)
    binjs.write_text("//", encoding="utf-8")
    monkeypatch.setattr(aw, "_repo_root", lambda: repo)
    got_bin, got_root = aw.find_dsh()
    assert got_bin == binjs and got_root == repo / "third_party" / "dsh"


def test_find_node_requires_supported_version(monkeypatch):
    monkeypatch.setattr(aw, "node_candidates", lambda: ["/old/node", "/new/node"])
    vers = {"/old/node": "22.19.0", "/new/node": "24.22.3"}
    monkeypatch.setattr(aw, "node_version", lambda p: vers.get(p, ""))
    assert aw.find_node() == "/new/node"

    monkeypatch.setattr(aw, "node_candidates", lambda: ["/old/node"])
    with pytest.raises(aw.AgentWebError, match="24\\.22\\.3"):
        aw.find_node()


def test_find_patch_template_prefers_profiles_dir(tmp_path: Path, monkeypatch):
    cfg = _cfg_with_template(tmp_path)
    monkeypatch.delenv("PHONECTL_AGENT_PATCH_TPL", raising=False)
    assert aw.find_patch_template(cfg) == cfg.profiles_dir / "agent-web" / "phone-ctl.patch.yml.tpl"


class _FakeProc:
    def __init__(self, rc=0, stdout_lines=None):
        self.returncode = rc
        self.pid = os.getpid()
        self._lines = list(stdout_lines or [])
        self.stdout = self._iter() if stdout_lines is not None else None
        self.killed = False
        self.terminated = False

    def _iter(self):
        while self._lines:
            yield self._lines.pop(0)

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True


def test_run_starts_dsh_writes_url_and_cleans_up(tmp_path: Path, monkeypatch):
    cfg = _cfg_with_template(tmp_path)
    dsh_root = tmp_path / "dsh"; dsh_root.mkdir()
    binjs = dsh_root / "apps" / "cli" / "lib" / "bin.js"
    binjs.parent.mkdir(parents=True); binjs.write_text("//", encoding="utf-8")

    url_file = cfg.data_root / "chat" / "agent-url.txt"
    seen_urls: list[str | None] = []

    class TracingStdout(_FakeProc):
        pass

    lines = [
        "dsh: warning: 1 entry did not activate",
        "dsh web: http://127.0.0.1:18830/?token=abc123",
        "ready",  # 第三行触发再取一次 seen（此时 url 文件刚写完）
    ]

    class TracingIter:
        def __init__(self):
            self.i = 0

        def __iter__(self):
            return self

        def __next__(self):
            if self.i >= len(lines):
                raise StopIteration
            seen_urls.append(url_file.read_text(encoding="utf-8") if url_file.exists() else None)
            self.i += 1
            return lines[self.i - 1]

    procs: list[_FakeProc] = []

    def fake_popen(argv, **kw):
        if "--profile" in argv:
            p = _FakeProc(rc=None)  # 还在跑：收尾时会被 terminate
            p.stdout = TracingIter()
            procs.append(p)
            return p
        procs.append(_FakeProc(rc=0))
        return procs[-1]

    monkeypatch.setattr(aw.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(aw, "find_node", lambda: "/fake/node")
    monkeypatch.setattr(aw, "find_dsh", lambda cfg=None: (binjs, dsh_root))
    monkeypatch.setattr(aw, "port_up", lambda *a, **kw: False)
    monkeypatch.setattr(aw, "_wait_port", lambda *a, **kw: True)

    rc = aw.run(cfg, port=18830, verbose=False)
    assert rc == 0
    # 读到 dsh web 那行后立刻写进了 agent-url.txt（下一轮 __next__ 时能看到）
    assert "http://127.0.0.1:18830/?token=abc123" in [u for u in seen_urls if u]
    # 收尾：url 文件删掉（避免 /agent/entry 跳到已失效的一次性 token）
    assert not url_file.exists()
    # 日志里有入口行
    assert "dsh web: http://127.0.0.1:18830/?token=abc123" in (cfg.data_root / "chat" / "agent-web.log").read_text(encoding="utf-8")
    # dsh 进程被收掉
    dsh_procs = [p for p in procs if p.stdout is not None]
    assert dsh_procs and dsh_procs[0].terminated


def test_run_noop_when_own_instance_already_listening(tmp_path: Path, monkeypatch):
    """端口上的实例是本程序起的（state 文件 pid 活着）→ 复用返回 0，且不动它写好的 agent-url.txt。"""
    cfg = _cfg_with_template(tmp_path)
    chat = cfg.data_root / "chat"
    chat.mkdir(parents=True, exist_ok=True)
    (chat / "agent-url.txt").write_text("http://127.0.0.1:18830/?token=keep", encoding="utf-8")
    aw._write_state(chat / aw.STATE_FILE, pid=os.getpid(), port=18830)
    monkeypatch.setattr(aw, "port_up", lambda *a, **kw: True)
    called = []
    monkeypatch.setattr(aw.subprocess, "Popen", lambda *a, **kw: called.append(a) or _FakeProc())
    assert aw.run(cfg, port=18830, verbose=False) == 0
    assert called == []
    assert (chat / "agent-url.txt").read_text(encoding="utf-8") == "http://127.0.0.1:18830/?token=keep"


def test_owned_instance_running_checks_pid_and_port(tmp_path: Path, monkeypatch):
    st = tmp_path / aw.STATE_FILE
    monkeypatch.setattr(aw, "port_up", lambda *a, **kw: True)
    aw._write_state(st, pid=os.getpid(), port=18830)
    assert aw.owned_instance_running(18830, st) is True
    assert aw.owned_instance_running(18831, st) is False
    aw._write_state(st, pid=99999999, port=18830)  # 不存在的 pid
    assert aw.owned_instance_running(18830, st) is False
    monkeypatch.setattr(aw, "port_up", lambda *a, **kw: False)
    aw._write_state(st, pid=os.getpid(), port=18830)
    assert aw.owned_instance_running(18830, st) is False


def test_pick_free_port_scans_forward_and_raises(monkeypatch):
    busy = {18830, 18831}
    monkeypatch.setattr(aw, "port_up", lambda p, *a, **kw: int(p) in busy)
    assert aw.pick_free_port(18830) == 18832
    monkeypatch.setattr(aw, "port_up", lambda *a, **kw: True)
    with pytest.raises(aw.AgentWebError, match="找不到空闲端口"):
        aw.pick_free_port(18830, attempts=3)


def test_run_switches_port_when_port_taken_by_foreign_process(tmp_path: Path, monkeypatch):
    """8830 被别的进程（源码态旧 dsh / 别的服务）占着 → 改起在 8831，agent-url.txt 写新端口。"""
    cfg = _cfg_with_template(tmp_path)
    dsh_root = tmp_path / "dsh"; dsh_root.mkdir()
    binjs = dsh_root / "apps" / "cli" / "lib" / "bin.js"
    binjs.parent.mkdir(parents=True); binjs.write_text("//", encoding="utf-8")
    busy = {18830}
    monkeypatch.setattr(aw, "port_up", lambda p, *a, **kw: int(p) in busy)
    monkeypatch.setattr(aw, "find_node", lambda: "/fake/node")
    monkeypatch.setattr(aw, "find_dsh", lambda cfg=None: (binjs, dsh_root))
    monkeypatch.setattr(aw, "_wait_port", lambda *a, **kw: True)
    argv_seen: list[list[str]] = []

    def fake_popen(argv, **kw):
        if "--profile" in argv:
            argv_seen.append(list(argv))
            p = _FakeProc(rc=0)
            p.stdout = iter(["dsh web: http://127.0.0.1:18831/?token=switched"])
            return p
        return _FakeProc(rc=0)

    monkeypatch.setattr(aw.subprocess, "Popen", fake_popen)
    assert aw.run(cfg, port=18830, verbose=False) == 0
    assert argv_seen and argv_seen[0][argv_seen[0].index("--port") + 1] == "18831"
    chat = cfg.data_root / "chat"
    assert not (chat / "agent-url.txt").exists()  # 结束时清掉
    assert not (chat / aw.STATE_FILE).exists()    # state 也清掉


def test_mcp_argv_source_and_frozen(monkeypatch):
    monkeypatch.setattr(aw.sys, "frozen", False, raising=False)
    assert aw.mcp_argv()[-2:] == ["-m", "phonectl"] or aw.mcp_argv()[-2:] == ["phonectl", "mcp"]
    assert aw.mcp_argv()[-1] == "mcp"
    monkeypatch.setattr(aw.sys, "frozen", True, raising=False)
    assert aw.mcp_argv() == [aw.sys.executable, "mcp"]


def test_ensure_profile_scope_copies_plugin_and_writes_package_json(tmp_path: Path):
    """打包态 chat/ 没有 package scope → cordis 按裸包名解析不到插件（failed to import）。

    ensure_profile_scope 要在 chat/ 下写最小 package.json，并把插件包拷进 chat/node_modules。
    """
    dsh_root = tmp_path / "dsh"
    plugin = dsh_root / "node_modules" / "@deepseek-ai" / "dsh-client-ui-phone-ctl"
    (plugin / "lib").mkdir(parents=True)
    (plugin / "package.json").write_text('{"name":"@deepseek-ai/dsh-client-ui-phone-ctl"}', encoding="utf-8")
    (plugin / "lib" / "client.js").write_text("//client", encoding="utf-8")
    (plugin / "lib" / "index.js").write_text("//index", encoding="utf-8")
    chat = tmp_path / "chat"
    dst = aw.ensure_profile_scope(chat, dsh_root)
    assert dst == chat / "node_modules" / "@deepseek-ai" / "dsh-client-ui-phone-ctl"
    import json as _json
    assert _json.loads((chat / "package.json").read_text(encoding="utf-8"))["private"] is True
    assert (dst / "package.json").is_file()
    assert (dst / "lib" / "client.js").read_text(encoding="utf-8") == "//client"
    assert (dst / "lib" / "index.js").is_file()
    # 没有插件（上游 stock）→ 不写 package.json、返回 None
    empty_root = tmp_path / "dsh2"; empty_root.mkdir()
    chat2 = tmp_path / "chat2"
    assert aw.ensure_profile_scope(chat2, empty_root) is None
    assert not (chat2 / "package.json").exists()


def test_ensure_profile_scope_repo_fork_layout(tmp_path: Path):
    """源码 fork：插件在 packages/client/ui-phone-ctl（pnpm workspace 源目录）。"""
    dsh_root = tmp_path / "dsh"
    src = dsh_root / "packages" / "client" / "ui-phone-ctl"
    (src / "lib").mkdir(parents=True)
    (src / "package.json").write_text("{}", encoding="utf-8")
    (src / "lib" / "client.js").write_text("//c", encoding="utf-8")
    (src / "lib" / "index.js").write_text("//i", encoding="utf-8")
    dst = aw.ensure_profile_scope(tmp_path / "chat", dsh_root)
    assert dst is not None and (dst / "lib" / "client.js").is_file()


def test_normalize_dsh_base_url():
    assert aw.normalize_dsh_base_url("https://api.deepseek.com") == "https://api.deepseek.com/anthropic"
    assert aw.normalize_dsh_base_url("https://api.deepseek.com/v1/") == "https://api.deepseek.com/anthropic"
    assert aw.normalize_dsh_base_url("https://api.deepseek.com/anthropic") == "https://api.deepseek.com/anthropic"
    assert aw.normalize_dsh_base_url("https://api.deepseek.com/anthropic/v1") == "https://api.deepseek.com/anthropic/v1"
    assert aw.normalize_dsh_base_url("https://my-gateway.example.com/v1") == ""
    assert aw.normalize_dsh_base_url("") == ""


def test_apply_dsh_llm_env_from_env_normalizes_base():
    env = {"DEEPSEEK_API_KEY": "sk-env", "DEEPSEEK_BASE_URL": "https://api.deepseek.com"}
    out = aw.apply_dsh_llm_env(env, "/nonexistent-data-root")
    assert out["DEEPSEEK_API_KEY"] == "sk-env"
    assert out["DEEPSEEK_BASE_URL"] == "https://api.deepseek.com/anthropic"


def test_apply_dsh_llm_env_reads_llm_json(tmp_path: Path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "llm.json").write_text(
        '{"api_key": "sk-file", "base_url": "https://api.deepseek.com", "model": "deepseek-chat"}',
        encoding="utf-8")
    out = aw.apply_dsh_llm_env({}, data)
    assert out["DEEPSEEK_API_KEY"] == "sk-file"
    assert out["DEEPSEEK_BASE_URL"] == "https://api.deepseek.com/anthropic"


def test_apply_dsh_llm_env_drops_unusable_custom_base(tmp_path: Path):
    out = aw.apply_dsh_llm_env({"DEEPSEEK_API_KEY": "sk", "DEEPSEEK_BASE_URL": "https://llm.internal/v1"},
                               tmp_path)
    assert "DEEPSEEK_BASE_URL" not in out and out["DEEPSEEK_API_KEY"] == "sk"
    # 什么都没有时也不乱加
    out2 = aw.apply_dsh_llm_env({}, tmp_path)
    assert "DEEPSEEK_API_KEY" not in out2 and "DEEPSEEK_BASE_URL" not in out2
