"""Agent 会话页（DSH Web，默认 8830）启动器。

对应 `scripts/agent-web.sh`，改成 Python 是因为打包版（Electron + PyInstaller 边车）要能直接拉起：
用户点「Agent 会话」时，Electron 主进程调 `phonectl agent-web`（见 packaging/desktop/electron/main.js）。

做的事：
1. 渲染 `profiles/agent-web/phone-ctl.patch.yml.tpl` → `<data_root>/chat/phone-ctl.patch.yml`（0600，含 token）；
   随包 dsh 自带 fork 的客户端插件 `@deepseek-ai/dsh-client-ui-phone-ctl` 时，末尾追加 insert 挂载它。
2. 确保 phone-ctl MCP（127.0.0.1:8841）在跑：没起就用同一 token 起 `phonectl mcp`。
3. 拉起 dsh：`<node> <dsh>/.../lib/bin.js --profile web --patch <patch> --no-open --port 8830`
   - node：内置优先（打包版随包 Node 24；dsh engines 要 ^24.22.3 || >=26.13.1），源码态回退 nvm / PATH；
   - dsh：`PHONECTL_DSH_DIR`（Electron 传 `Resources/agent/dsh`）→ 边车同级 `../agent/dsh`
     → 源码仓库 `third_party/dsh`（可选；按 UPSTREAM.md 拉取/构建，缺省用 npx）。
4. 读 stdout 的 `dsh web: <url>`（带一次性 token）写 `<data_root>/chat/agent-url.txt`（0600），
   `GET /agent/entry` 302 就用它。
5. 前台守到子进程退出；SIGTERM/SIGINT 时把起的子进程一起收掉（Electron 退出不会留孤儿）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from phonectl import bins

PATCH_TPL_REL = Path("agent-web") / "phone-ctl.patch.yml.tpl"
PATCH_PLACEHOLDERS = (
    ("PHONECTL_TOKEN", "__PHONECTL_TOKEN__"),
    ("MCP_URL", "__MCP_URL__"),
    ("WORKSPACE_ROOT", "__WORKSPACE_ROOT__"),
    ("SKILLS_DIR", "__SKILLS_DIR__"),
)
PLUGIN_NAME = "@deepseek-ai/dsh-client-ui-phone-ctl"
PLUGIN_INSERT = (
    "\n# phone-ctl 客户端插件（fork 构建）\n"
    "- insert:\n"
    "    - id: ui-phone-ctl\n"
    f"      name: '{PLUGIN_NAME}'\n"
)
_URL_RE = re.compile(r"dsh web:\s*(https?://\S+)")


class AgentWebError(RuntimeError):
    pass


# ---------------- Node 版本 ----------------
def node_version_ok(version: str) -> bool:
    """dsh engines: node ^24.22.3 || >=26.13.1。"""
    nums = re.findall(r"\d+", str(version or ""))
    if len(nums) < 3:
        return False
    a, b, c = (int(nums[0]), int(nums[1]), int(nums[2]))
    if a == 24:
        return (b, c) >= (22, 3)
    if a == 26:
        return (b, c) >= (13, 1)
    return a > 26


def node_version(node: str) -> str:
    """跑 `node -v` 取版本号（失败返回 ""）。"""
    try:
        p = subprocess.run([node, "-v"], capture_output=True, text=True, timeout=8)
    except Exception:  # noqa: BLE001
        return ""
    out = (p.stdout or p.stderr or "").strip()
    return out[1:] if out.startswith("v") else out


def node_candidates() -> list[str]:
    """候选 node 路径（按优先级）：env → 内置/PATH → nvm（新→旧）→ homebrew。"""
    out: list[str] = []
    envp = (os.environ.get("PHONECTL_AGENT_NODE") or "").strip()
    if envp:
        out.append(envp)
    try:
        hit = bins.resolve("node")
        if hit:
            out.append(hit)
    except Exception:  # noqa: BLE001
        pass
    for p in (shutil.which("node"),):
        if p:
            out.append(p)
    nvm = Path.home() / ".nvm" / "versions" / "node"
    if nvm.is_dir():
        def _key(p: Path) -> tuple[int, ...]:
            return tuple(int(x) for x in re.findall(r"\d+", p.name)) or (0,)
        for d in sorted(nvm.iterdir(), key=_key, reverse=True):
            cand = d / "bin" / "node"
            if cand.is_file():
                out.append(str(cand))
    out += ["/opt/homebrew/bin/node", "/usr/local/bin/node"]
    seen: set[str] = set()
    uniq: list[str] = []
    for p in out:
        if p and p not in seen and Path(p).is_file():
            seen.add(p)
            uniq.append(p)
    return uniq


def find_node() -> str:
    """找一个满足 dsh engines 的 node；找不到抛 AgentWebError（带看到的版本）。"""
    seen: list[str] = []
    for cand in node_candidates():
        ver = node_version(cand)
        if ver:
            seen.append(f"{cand} v{ver}")
        if ver and node_version_ok(ver):
            return cand
    raise AgentWebError(
        "需要 Node ^24.22.3 或 >=26.13.1（dsh 的 engines 要求）。"
        + (f" 已看到: {'; '.join(seen[:5])}" if seen else " 没找到 node。")
    )


# ---------------- dsh / patch ----------------
def _repo_root() -> Path | None:
    cand = Path(__file__).resolve().parents[1]
    return cand if (cand / "phonectl" / "cli.py").is_file() else None


def dsh_bin_candidates(cfg: Any = None) -> list[tuple[Path, Path]]:
    """候选 (dsh 入口 bin.js, dsh 根目录)；按优先级排序（打包随包 → 源码仓库）。"""
    roots: list[Path] = []
    env_dir = (os.environ.get("PHONECTL_DSH_DIR") or "").strip()
    if env_dir:
        roots.append(Path(env_dir))
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        # PyInstaller onedir：_MEIPASS = Contents/Resources/bin/_internal → 上两级是 Resources
        roots.append(Path(meipass).parent.parent / "agent" / "dsh")
        roots.append(Path(meipass).parent / "agent" / "dsh")
        roots.append(Path(meipass) / "agent" / "dsh")
    repo = _repo_root()
    if repo:
        roots.append(repo / "third_party" / "dsh")
    res: list[tuple[Path, Path]] = []
    for root in roots:
        root = root.expanduser()
        for rel in ("node_modules/@deepseek-ai/dsh/lib/bin.js", "apps/cli/lib/bin.js"):
            p = root / rel
            if p.is_file():
                res.append((p, root))
                break
    return res


def find_dsh(cfg: Any = None) -> tuple[Path, Path]:
    cands = dsh_bin_candidates(cfg)
    if not cands:
        raise AgentWebError(
            "没找到 DSH 运行时（@deepseek-ai/dsh）。打包版应随包在 Resources/agent/dsh；"
            "源码态用 PHONECTL_DSH_DIR，或按 third_party/dsh/UPSTREAM.md 构建（默认可用 npx）"
        )
    return cands[0]


def _plugin_available(dsh_root: Path) -> bool:
    if (dsh_root / "node_modules" / PLUGIN_NAME / "lib" / "client.js").is_file():
        return True
    # 源码仓库的 fork：pnpm workspace 里的原始包
    return (dsh_root / "packages" / "client" / "ui-phone-ctl" / "lib" / "client.js").is_file()


def find_patch_template(cfg: Any) -> Path:
    envp = (os.environ.get("PHONECTL_AGENT_PATCH_TPL") or "").strip()
    if envp and Path(envp).is_file():
        return Path(envp)
    cands: list[Path] = []
    profiles = getattr(cfg, "profiles_dir", None)
    if profiles:
        cands.append(Path(profiles) / PATCH_TPL_REL)
    repo = _repo_root()
    if repo:
        cands.append(repo / "profiles" / PATCH_TPL_REL)
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        cands.append(Path(meipass) / "profiles" / PATCH_TPL_REL)
    for p in cands:
        if p.is_file():
            return p
    raise AgentWebError(f"找不到 Agent 会话页模板 {PATCH_TPL_REL}（找过: {[str(c) for c in cands]}）")


def render_patch(template: str, *, token: str, mcp_url: str, workspace_root: str,
                 skills_dir: str, with_plugin: bool) -> str:
    """把模板占位符换成真实值；带插件时末尾追加 insert 挂载 phone-ctl 客户端插件。"""
    text = str(template or "")
    values = {"PHONECTL_TOKEN": token, "MCP_URL": mcp_url,
              "WORKSPACE_ROOT": workspace_root, "SKILLS_DIR": skills_dir}
    for key, ph in PATCH_PLACEHOLDERS:
        text = text.replace(ph, str(values.get(key) or ""))
    if with_plugin:
        text = text.rstrip("\n") + "\n" + PLUGIN_INSERT
    return text


def read_token(cfg: Any) -> str:
    token = str(getattr(cfg, "token", "") or "").strip()
    if token:
        return token
    try:
        return (Path(cfg.data_root) / "token").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def write_patch(cfg: Any, *, dsh_root: Path, chat_dir: Path, mcp_url: str,
                workspace_root: Path, skills_dir: Path) -> Path:
    """渲染并写出 patch（0600），返回路径。"""
    tpl = find_patch_template(cfg).read_text(encoding="utf-8")
    text = render_patch(tpl, token=read_token(cfg), mcp_url=mcp_url,
                        workspace_root=str(workspace_root), skills_dir=str(skills_dir),
                        with_plugin=_plugin_available(dsh_root))
    chat_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(chat_dir, 0o700)
    except OSError:
        pass
    out = chat_dir / "phone-ctl.patch.yml"
    out.write_text(text, encoding="utf-8")
    os.chmod(out, 0o600)
    return out


def ensure_profile_scope(chat_dir: Path, dsh_root: Path) -> Path | None:
    """让 cordis 加载器能按裸包名解析 phone-ctl 客户端插件（打包态必需）。

    cordis-plugin-loader 用 `createResolve(baseUrl)`：从 patch 文件所在目录向上找最近的
    `package.json` 作为 package scope，再在 `<scope>/.cordis/resolve.mjs` 里 `import.meta.resolve`
    解析 `@deepseek-ai/dsh-client-ui-phone-ctl`。打包态的 chat/ 目录没有 package.json /
    node_modules → 解析失败（日志 `ui-phone-ctl (...): failed to import: ModuleNotFoundError`）。
    所以在 chat/ 下放一个最小 package.json，并把插件包（~80KB）拷进 chat/node_modules。
    """
    src = dsh_root / "node_modules" / PLUGIN_NAME
    if not (src / "lib" / "client.js").is_file():
        alt = dsh_root / "packages" / "client" / "ui-phone-ctl"
        if not (alt / "lib" / "client.js").is_file():
            return None
        src = alt
    chat_dir.mkdir(parents=True, exist_ok=True)
    pkg = chat_dir / "package.json"
    if not pkg.is_file():
        pkg.write_text(json.dumps({"name": "phonectl-agent-profile", "private": True},
                                  ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    dst = chat_dir / "node_modules" / PLUGIN_NAME
    (dst / "lib").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src / "package.json", dst / "package.json")
    for name in ("client.js", "index.js"):
        f = src / "lib" / name
        if f.is_file():
            shutil.copyfile(f, dst / "lib" / name)
    return dst


def dsh_argv(node: str, dsh_bin: Path, patch: Path, port: int, *,
             public_url: str = "", trusted_hosts: list[str] | None = None) -> list[str]:
    argv = [str(node), str(dsh_bin), "--profile", "web", "--patch", str(patch),
            "--no-open", "--port", str(int(port))]
    if public_url:
        argv += ["--public-url", public_url]
    for h in trusted_hosts or []:
        argv += ["--trusted-host", str(h)]
    return argv


# ---------------- 端口 / 子进程 ----------------
def port_up(port: int, host: str = "127.0.0.1", timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _wait_port(port: int, timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if port_up(port):
            return True
        time.sleep(0.25)
    return False


def mcp_argv() -> list[str]:
    """起 MCP server 的命令（冻结态 `phonectl mcp`；源码态 `python -m phonectl mcp`）。"""
    if getattr(sys, "frozen", False):
        return [sys.executable, "mcp"]
    return [sys.executable, "-m", "phonectl", "mcp"]


def normalize_dsh_base_url(url: str) -> str:
    """把 OpenAI 兼容的 base_url 归一成 DSH（Anthropic Messages）能用的地址；不可用返回 ""。

    DSH 走 Anthropic Messages 协议：官方 DeepSeek 要用 https://api.deepseek.com/anthropic；
    旧的坑：DEEPSEEK_BASE_URL=https://api.deepseek.com（不带 /anthropic）→ 对话 HTTP 404。
    """
    u = (url or "").strip().rstrip("/")
    if not u:
        return ""
    if "/anthropic" in u:
        return u
    if u in ("https://api.deepseek.com", "https://api.deepseek.com/v1",
             "http://api.deepseek.com", "https://api.deepseek.com/beta"):
        return "https://api.deepseek.com/anthropic"
    return ""  # 其它自定义（OpenAI 兼容）地址 DSH 不能直接用 → 交给 DSH 默认 / Models 页设置


def apply_dsh_llm_env(env: dict[str, str], data_root: str | Path) -> dict[str, str]:
    """给 dsh 子进程补 LLM 凭据/地址（就地改 env 并返回）。

    - DEEPSEEK_API_KEY：环境里有就沿用；没有则读 phone-ctl「AI 设置」`<data_root>/llm.json` 的 api_key；
    - DEEPSEEK_BASE_URL：归一成 DSH 能用的 Anthropic 地址；归一不了就删掉（别让错地址传给 dsh → 404）。
    """
    out = dict(env)
    key = (out.get("DEEPSEEK_API_KEY") or "").strip()
    base = (out.get("DEEPSEEK_BASE_URL") or "").strip().rstrip("/")
    if not key or not base:
        try:
            from phonectl.ai.llm import load_llm_settings

            s = load_llm_settings(data_root)
            if not key:
                key = str(s.get("api_key") or "").strip()
            if not base:
                base = str(s.get("base_url") or "").strip().rstrip("/")
        except Exception:  # noqa: BLE001
            pass
    if key:
        out["DEEPSEEK_API_KEY"] = key
    norm = normalize_dsh_base_url(base)
    if norm:
        out["DEEPSEEK_BASE_URL"] = norm
    else:
        out.pop("DEEPSEEK_BASE_URL", None)
    return out


def _child_env(token: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    if token:
        env["PHONECTL_TOKEN"] = token
    env.setdefault("PYTHONUNBUFFERED", "1")
    if extra:
        env.update(extra)
    return env


def _kill(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
    except Exception:  # noqa: BLE001
        return
    try:
        proc.wait(timeout=3)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


STATE_FILE = "agent-web.state.json"
_PORT_SCAN = 20


def _read_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001
        return {}


def _pid_alive(pid: int) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if sys.platform == "win32":
        # Windows 上 os.kill(pid, 0) 会向控制台发 CTRL_C_EVENT，不能用来探活
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
        return True
    except Exception:  # noqa: BLE001
        return False


def owned_instance_running(port: int, state_path: Path) -> bool:
    """端口上的服务是不是本程序起的：state 文件里的 pid 还活着、端口一致、端口在监听。"""
    st = _read_state(state_path)
    try:
        pid = int(st.get("pid") or 0)
        st_port = int(st.get("port") or 0)
    except (TypeError, ValueError):
        return False
    return bool(pid and st_port == int(port) and _pid_alive(pid) and port_up(port))


def pick_free_port(start: int, *, attempts: int = _PORT_SCAN) -> int:
    """从 start 起往后找第一个没人监听的端口；全被占抛 AgentWebError。"""
    for p in range(int(start), int(start) + attempts):
        if not port_up(p):
            return p
    raise AgentWebError(f"端口 {start}–{start + attempts - 1} 都被占用，找不到空闲端口跑 Agent 会话页")


def _write_state(state_path: Path, *, pid: int, port: int) -> None:
    try:
        state_path.write_text(json.dumps({"pid": int(pid), "port": int(port),
                                          "started_at": time.time()}, ensure_ascii=False),
                              encoding="utf-8")
        os.chmod(state_path, 0o600)
    except OSError:
        pass


def run(cfg: Any, *, port: int | None = None, with_mcp: bool = True,
        ready_timeout: float = 90.0, verbose: bool = True) -> int:
    """前台跑 agent-web（dsh web + MCP），直到子进程退出或收到 SIGTERM。返回退出码。"""
    port = int(port or os.environ.get("PHONECTL_AGENT_PORT", "8830") or 8830)
    data_root = Path(cfg.data_root)
    chat_dir = data_root / "chat"
    chat_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(chat_dir, 0o700)
    except OSError:
        pass
    url_file = chat_dir / "agent-url.txt"
    log_path = chat_dir / "agent-web.log"
    state_path = chat_dir / STATE_FILE

    if port_up(port):
        if owned_instance_running(port, state_path):
            # 本程序起的实例还活着（重复点/手动再跑）：复用它，不动它写好的 agent-url.txt
            if verbose:
                print(f"agent-web 已在运行: http://127.0.0.1:{port}/")
            return 0
        # 端口被别的进程占着（源码态旧 dsh / 别的服务）→ 换空闲端口；别把别人的服务当自己的用
        new_port = pick_free_port(port + 1)
        if verbose:
            print(f"端口 {port} 被其它进程占用（不是 agent-web 起的），改用空闲端口 {new_port}")
        port = new_port
    url_file.unlink(missing_ok=True)

    token = read_token(cfg)
    mcp_port = int(getattr(cfg, "mcp_port", 8841) or 8841)
    mcp_url = f"http://127.0.0.1:{mcp_port}/mcp"
    workspace_root = chat_dir / "workspace-root"
    dsh_home = chat_dir / "dsh-home"
    skills_dir = Path(os.environ.get("PHONECTL_AGENT_SKILLS_DIR") or (Path(cfg.profiles_dir) / "skills"))

    node = find_node()
    dsh_bin, dsh_root = find_dsh(cfg)
    patch = write_patch(cfg, dsh_root=dsh_root, chat_dir=chat_dir, mcp_url=mcp_url,
                        workspace_root=workspace_root, skills_dir=skills_dir)
    ensure_profile_scope(chat_dir, dsh_root)
    for d in (workspace_root, dsh_home):
        d.mkdir(parents=True, exist_ok=True)

    children: list[subprocess.Popen] = []
    mcp_proc: subprocess.Popen | None = None
    dsh_proc: subprocess.Popen | None = None
    stop = threading.Event()

    def _on_signal(signum, _frame):  # noqa: ANN001
        stop.set()
        _kill(dsh_proc)
        _kill(mcp_proc)

    old_handlers = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            old_handlers[sig] = signal.signal(sig, _on_signal)
        except Exception:  # noqa: BLE001
            pass

    logf = open(log_path, "a", encoding="utf-8")  # noqa: SIM115

    def emit(line: str) -> None:
        try:
            logf.write(line + "\n")
            logf.flush()
        except Exception:  # noqa: BLE001
            pass
        if verbose:
            try:
                print(line, flush=True)
            except Exception:  # noqa: BLE001
                pass

    try:
        if with_mcp and not port_up(mcp_port):
            mcp_proc = subprocess.Popen(mcp_argv(), stdout=logf, stderr=logf,
                                        env=_child_env(token),
                                        cwd=str(_repo_root() or data_root))
            children.append(mcp_proc)
            if not _wait_port(mcp_port, 10.0):
                raise AgentWebError(f"MCP server 没起来（127.0.0.1:{mcp_port}）；看 {chat_dir / 'chat'} 日志")

        argv = dsh_argv(node, dsh_bin, patch, port,
                        public_url=(os.environ.get("PHONECTL_AGENT_PUBLIC_URL") or ""),
                        trusted_hosts=(os.environ.get("PHONECTL_AGENT_TRUSTED_HOSTS") or "").split())
        emit(f"phone-ctl agent-web → http://127.0.0.1:{port}/")
        emit(f"  MCP: {mcp_url} · DSH_HOME: {dsh_home} · workspace-root: {workspace_root}")
        dsh_env = apply_dsh_llm_env(
            _child_env(token, {"DSH_HOME": str(dsh_home), "DSH_TELEMETRY_DISABLED": "1"}),
            data_root,
        )
        _write_state(state_path, pid=os.getpid(), port=port)
        dsh_proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, bufsize=1, env=dsh_env,
                                    cwd=str(workspace_root))
        children.append(dsh_proc)
        assert dsh_proc.stdout is not None
        deadline = time.monotonic() + ready_timeout
        for line in dsh_proc.stdout:
            line = line.rstrip("\n")
            emit(line)
            m = _URL_RE.search(line)
            if m:
                try:
                    url_file.write_text(m.group(1), encoding="utf-8")
                    os.chmod(url_file, 0o600)
                except OSError:
                    pass
            if stop.is_set():
                break
            if time.monotonic() > deadline and not url_file.exists():
                emit(f"⚠ 超时 {ready_timeout:.0f}s 未拿到 dsh web 入口 URL")
                deadline = float("inf")
        rc = dsh_proc.wait(timeout=5) if dsh_proc.poll() is None else dsh_proc.returncode
        return int(rc or 0)
    finally:
        _kill(dsh_proc)
        _kill(mcp_proc)
        try:
            url_file.unlink(missing_ok=True)
        except OSError:
            pass
        st = _read_state(state_path)
        if int(st.get("pid") or 0) in (0, os.getpid()):
            try:
                state_path.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            logf.close()
        except Exception:  # noqa: BLE001
            pass
        for sig, h in old_handlers.items():
            try:
                signal.signal(sig, h)
            except Exception:  # noqa: BLE001
                pass
