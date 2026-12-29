"""客户端更新：检查（复用 upgrade.check_update）/ 下载（sha256+size 校验）/ 安装。

- macOS：dmg → 校验 codesign → 交接脚本 `handoff-update.sh` 替换 .app 并重开；
- Windows：绿色 zip → 解包 robocopy /MIR 覆盖安装目录 → PowerShell 交接脚本 `handoff-update.ps1`
  （等旧进程退出 → 结束旧 Electron 窗口 → 替换，失败回滚 → 启动新 PhoneCtl.exe）。

安全口径：
- 下载先写 `.<name>.part`，校验大小与 sha256 都通过后才 `os.replace` 成正式文件；校验失败删临时文件并报错。
- 安装前校验新包 `codesign --verify --deep --strict` 通过、`Identifier` 与当前 app 一致、Team ID 两边都有时必须相同；
  ad-hoc / 未签名时两边 Team 都为空 → 只告警不阻断（文案写明「跳过 Team 校验」）。
- 替换不在本进程里做：生成 `$DATA_DIR/handoff-update.sh`（等旧 pid 退出 → 移动旧 .app 到 .old → ditto 新 app →
  xattr 去隔离标记 → 失败回滚 → detach dmg → open 新 app），由独立的 sh 进程执行；任何前置失败都不动已装应用。
"""
from __future__ import annotations

import hashlib
import os
import zipfile
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

from phonectl import __version__, platforms, upgrade

HANDOFF_SCRIPT = "handoff-update.sh"
WIN_HANDOFF_SCRIPT = "handoff-update.ps1"


class UpdateError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def manifest_configured() -> bool:
    return bool((os.environ.get("PHONECTL_UPDATE_MANIFEST") or "").strip())


def check(manifest_src: str | None = None, *, current: str | None = None,
          plat: str | None = None) -> dict[str, Any]:
    """读 manifest 并比对版本；失败抛 UpdateError（no_manifest / manifest_not_found / bad_manifest …）。"""
    try:
        m = upgrade.load_manifest(manifest_src)
    except upgrade.UpgradeError as exc:
        raise UpdateError(exc.code, exc.message) from exc
    try:
        return upgrade.check_update(m, current=current, plat=plat)
    except upgrade.UpgradeError as exc:
        raise UpdateError(exc.code, exc.message) from exc


# ---------------------------------------------------------------- 下载
def _filename_from_url(url: str) -> str:
    path = urllib.parse.unquote(urllib.parse.urlparse(url).path)
    name = Path(path).name or "PhoneCtl-update.bin"
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    return name or "PhoneCtl-update.bin"


def _resolve_url(url: str, base: str = "") -> str:
    if url.startswith(("http://", "https://", "file://")):
        return url
    if base.startswith(("http://", "https://", "file://")):
        return urllib.parse.urljoin(base, url)
    if base:
        return str((Path(base).expanduser().parent / url).resolve())
    return str(Path(url).expanduser().resolve())


class _open_source:
    """打开下载源（http(s) / file:// / 本地路径），返回带 read() 的二进制流。"""

    def __init__(self, url: str, timeout: float = 30.0):
        self.url = url
        self.timeout = timeout
        self._fh: Any = None

    def __enter__(self) -> Any:
        if self.url.startswith(("http://", "https://")):
            req = urllib.request.Request(self.url, headers={"User-Agent": f"phonectl/{__version__}"})
            self._fh = urllib.request.urlopen(req, timeout=self.timeout)  # noqa: S310
        elif self.url.startswith("file://"):
            u = urllib.parse.urlparse(self.url)
            self._fh = open(urllib.request.url2pathname(u.path), "rb")
        else:
            self._fh = open(self.url, "rb")
        return self._fh

    def __exit__(self, *exc: Any) -> None:
        try:
            if self._fh is not None:
                self._fh.close()
        except Exception:  # noqa: BLE001
            pass


def download(art: dict[str, Any], out_dir: str | Path | None = None, *, base: str = "",
             timeout: float = 30.0, retries: int = 1,
             progress: Callable[[int, int | None], None] | None = None) -> dict[str, Any]:
    """下载产物到 out_dir（默认 ~/Downloads），校验 size/sha256；成功返回 {ok,path,size,sha256,url}。"""
    url = str((art or {}).get("url") or "").strip()
    if not url:
        raise UpdateError("no_artifact", "manifest 里没有当前平台的下载地址")
    url = _resolve_url(url, base)
    out = Path(out_dir).expanduser() if out_dir else (Path.home() / "Downloads")
    out.mkdir(parents=True, exist_ok=True)
    dest = out / _filename_from_url(url)
    part = out / f".{dest.name}.part"
    want_sha = str((art or {}).get("sha256") or "").strip().lower()
    want_size = (art or {}).get("size")
    last_exc: Exception | None = None
    for attempt in range(int(retries) + 1):
        h = hashlib.sha256()
        total = 0
        try:
            with _open_source(url, timeout) as resp, open(part, "wb") as f:
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    h.update(chunk)
                    total += len(chunk)
                    if progress:
                        progress(total, int(want_size) if want_size not in (None, "") else None)
            got = h.hexdigest()
            if want_size not in (None, "") and int(want_size) != total:
                raise UpdateError("size_mismatch", f"下载大小 {total} 字节 != manifest 声明 {want_size} 字节")
            if want_sha and got != want_sha:
                raise UpdateError("sha256_mismatch", f"sha256 校验失败：{got} != {want_sha}")
            os.replace(part, dest)
            return {"ok": True, "path": str(dest), "size": total, "sha256": got, "url": url}
        except UpdateError:
            part.unlink(missing_ok=True)
            raise
        except Exception as exc:  # noqa: BLE001 - 网络/IO 错误按 retries 重试
            last_exc = exc
            part.unlink(missing_ok=True)
            if attempt < int(retries):
                time.sleep(0.5)
                continue
    raise UpdateError("download_failed", f"{type(last_exc).__name__}: {last_exc}")


# ---------------------------------------------------------------- 安装（macOS）
def _sh_quote(s: str | Path) -> str:
    return "'" + str(s).replace("'", "'\"'\"'") + "'"


def _run(runner: Callable[..., Any], cmd: list[str]) -> tuple[int, str]:
    try:
        res = runner(cmd, capture_output=True, text=True)
    except FileNotFoundError as exc:
        return 127, f"{exc}"
    rc = getattr(res, "returncode", 0 if res is None else 1)
    out = (getattr(res, "stdout", "") or "") + (getattr(res, "stderr", "") or "")
    return int(rc if rc is not None else 0), out


def codesign_info(runner: Callable[..., Any], app_path: Path) -> dict[str, str]:
    """读 `codesign -dv` 的 Identifier / TeamIdentifier / Signature（注意 codesign 写 stderr）。"""
    rc, out = _run(runner, ["codesign", "-dv", "--verbose=4", str(app_path)])
    if rc != 0:
        raise UpdateError("signature_invalid", f"codesign -dv 失败: {out.strip()[:200]}")
    ident = re.search(r"^Identifier=(\S+)", out, re.M)
    team = re.search(r"^TeamIdentifier=(\S+)", out, re.M)
    sig = re.search(r"^Signature=(\S+)", out, re.M)
    team_v = team.group(1) if team else ""
    if team_v in ("not", "<none>", "none", "unset"):
        team_v = ""
    return {"identifier": ident.group(1) if ident else "", "team": team_v,
            "signature": sig.group(1) if sig else ""}


def current_app_path() -> Path | None:
    """当前 .app 路径（仅在 frozen 打包运行时才有）。"""
    if not platforms.is_frozen():
        return None
    p = Path(sys.executable).resolve()
    for parent in [p] + list(p.parents):
        if parent.suffix == ".app":
            return parent
    return None


def _writable_target_dir(preferred: Path | None) -> Path | None:
    """目标安装目录：显式指定 → /Applications（可写时）→ ~/Applications。"""
    cands: list[Path] = []
    if preferred is not None:
        cands.append(Path(preferred).expanduser())
    else:
        cands += [Path("/Applications"), Path.home() / "Applications"]
    for d in cands:
        try:
            d.mkdir(parents=True, exist_ok=True)
            if os.access(d, os.W_OK | os.X_OK):
                return d
        except OSError:
            continue
    return None


def handoff_script(*, target_app: Path, new_app: Path, mount: Path, wait_pids: list[int],
                   data_dir: Path, open_after: bool = True, log_name: str = "desktop-update.log") -> str:
    """生成替换脚本正文（等旧进程退出 → 替换 → 失败回滚 → detach → open）。"""
    pids = " ".join(str(int(p)) for p in (wait_pids or [])) or "999999999"
    open_line = 'open "$TARGET"' if open_after else "true"
    return f"""#!/bin/sh
# phonectl 自动更新交接脚本（`client update --apply` 生成；等旧进程退出后替换 .app 并重新打开）
LOG={_sh_quote(Path(data_dir) / log_name)}
exec >>"$LOG" 2>&1
echo "== $(date '+%Y-%m-%d %H:%M:%S') handoff-update start =="
TARGET={_sh_quote(target_app)}
NEW={_sh_quote(new_app)}
MOUNT={_sh_quote(mount)}
for pid in {pids}; do
  i=0
  while kill -0 "$pid" 2>/dev/null && [ "$i" -lt 120 ]; do sleep 0.5; i=$((i+1)); done
done
mkdir -p "$(dirname "$TARGET")"
rm -rf "$TARGET.old"
if [ -e "$TARGET" ]; then
  mv "$TARGET" "$TARGET.old" || {{ echo "move old failed"; exit 8; }}
fi
if ! ditto "$NEW" "$TARGET"; then
  echo "ditto failed, rollback"
  rm -rf "$TARGET"
  [ -e "$TARGET.old" ] && mv "$TARGET.old" "$TARGET"
  hdiutil detach "$MOUNT" >/dev/null 2>&1
  exit 1
fi
xattr -dr com.apple.quarantine "$TARGET" 2>/dev/null
rm -rf "$TARGET.old"
hdiutil detach "$MOUNT" >/dev/null 2>&1
echo "replaced: $TARGET"
{open_line}
echo "== $(date '+%Y-%m-%d %H:%M:%S') done =="
"""


def _default_spawn(cmd: list[str]) -> Any:
    kw: dict[str, Any] = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if sys.platform == "win32":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    else:
        kw["start_new_session"] = True
    return subprocess.Popen(cmd, **kw)


def apply_update(dmg: str | Path, *, data_dir: str | Path, current_app: Path | None = None,
                 target_dir: Path | None = None, runner: Callable[..., Any] = subprocess.run,
                 spawn: Callable[[list[str]], Any] | None = None, wait_pids: list[int] | None = None,
                 open_after: bool = True) -> dict[str, Any]:
    """挂载 dmg → 校验新 app 签名/Identifier/Team → 生成并启动交接脚本。

    任何校验失败都会 detach 挂载点并抛 UpdateError，**不动**已安装的 app。
    """
    if sys.platform != "darwin":
        raise UpdateError("unsupported_platform", "自动安装目前只支持 macOS（Windows 走绿色 zip 覆盖，见 docs/desktop.md）")
    dmg_p = Path(dmg).expanduser()
    if not dmg_p.is_file():
        raise UpdateError("dmg_not_found", f"安装包不存在: {dmg_p}")
    data = Path(data_dir)
    data.mkdir(parents=True, exist_ok=True)
    mount = Path(tempfile.mkdtemp(prefix="phonectl-update-"))

    def _detach() -> None:
        _run(runner, ["hdiutil", "detach", str(mount), "-quiet"])

    rc, out = _run(runner, ["hdiutil", "attach", str(dmg_p), "-nobrowse", "-noautoopen",
                            "-mountpoint", str(mount)])
    if rc != 0:
        _detach()
        raise UpdateError("attach_failed", f"挂载 dmg 失败: {out.strip()[:200]}")
    try:
        apps = sorted(p for p in mount.glob("*.app") if p.is_dir())
        if not apps:
            raise UpdateError("no_app_in_dmg", f"dmg 里没有 .app: {mount}")
        new_app = apps[0]

        rc, out = _run(runner, ["codesign", "--verify", "--deep", "--strict", str(new_app)])
        if rc != 0:
            raise UpdateError("signature_invalid", f"新包代码签名校验失败: {out.strip()[:200]}")
        info_new = codesign_info(runner, new_app)

        cur_app = current_app or current_app_path()
        warnings: list[str] = []
        info_cur: dict[str, str] | None = None
        if cur_app and Path(cur_app).is_dir():
            try:
                info_cur = codesign_info(runner, Path(cur_app))
            except UpdateError as exc:
                warnings.append(f"当前 app 无法读取签名信息（{exc.code}），跳过 Identifier/Team 比对")
        if info_cur is not None:
            if info_new["identifier"] and info_cur["identifier"] and info_new["identifier"] != info_cur["identifier"]:
                raise UpdateError("identifier_mismatch",
                                  f"Bundle Identifier 不一致：新包 {info_new['identifier']} / 当前 {info_cur['identifier']}")
            t_new, t_cur = info_new["team"], info_cur["team"]
            if t_new and t_cur and t_new != t_cur:
                raise UpdateError("team_mismatch", f"Team ID 不一致：新包 {t_new} / 当前 {t_cur}")
            if not t_new or not t_cur:
                warnings.append("未签名/adhoc 版本跳过 Team 校验（仅校验了代码签名完整性）")
        else:
            warnings.append("未找到当前 .app（源码模式或强制模式），只校验了新包签名与 Identifier")

        tdir = _writable_target_dir(target_dir)
        if tdir is None:
            raise UpdateError("target_not_writable", "目标安装目录不可写（/Applications 与 ~/Applications 都不行）")
        target_app = tdir / new_app.name

        script = data / HANDOFF_SCRIPT
        text = handoff_script(target_app=target_app, new_app=new_app, mount=mount,
                              wait_pids=list(wait_pids or []), data_dir=data, open_after=open_after)
        script.write_text(text, encoding="utf-8")
        os.chmod(script, 0o755)
        sp = spawn or _default_spawn
        proc = sp(["/bin/sh", str(script)])
        return {
            "ok": True,
            "script": str(script),
            "target": str(target_app),
            "mount": str(mount),
            "new_app": str(new_app),
            "codesign": {"identifier": info_new["identifier"], "team": info_new["team"],
                         "signature": info_new["signature"]},
            "warnings": warnings,
            "pid": getattr(proc, "pid", None),
            "log": str(data / "desktop-update.log"),
        }
    except UpdateError:
        _detach()
        raise
    except Exception:
        _detach()
        raise

# ---------------------------------------------------------------- 安装（Windows 绿色 zip）
def current_install_dir() -> Path | None:
    """当前安装目录（Windows 绿色 zip = PhoneCtl.exe 所在目录；仅冻结态可知）。

    Electron 壳布局：`<install>/resources/bin/phonectl.exe` → 安装根 `<install>`
    （`resources/bin` 绝不能当安装目录，否则交接脚本会把新包盖进 sidecar 目录）；
    裸 PyInstaller onedir：`<dir>/phonectl.exe` → `<dir>`。
    `PHONECTL_INSTALL_DIR`（Electron 主进程注入）优先。
    """
    if not platforms.is_frozen():
        return None
    env = os.environ.get("PHONECTL_INSTALL_DIR")
    if env:
        return Path(env).expanduser().resolve()
    d = Path(sys.executable).resolve().parent
    if d.name.lower() == "bin" and d.parent.name.lower() == "resources":
        return d.parent.parent
    return d


def _ps_quote(s: str | Path) -> str:
    """PowerShell 单引号字符串：内部的 ' 要写成 ''。"""
    return "'" + str(s).replace("'", "''") + "'"


def win_exe_in_zip(zip_path: str | Path) -> str | None:
    """zip 里的 PhoneCtl.exe 相对路径（取层级最浅的一个）；找不到返回 None。"""
    try:
        with zipfile.ZipFile(Path(zip_path)) as zf:
            names = [n for n in zf.namelist()
                     if n.replace("\\", "/").rsplit("/", 1)[-1].lower() == "phonectl.exe"]
    except (zipfile.BadZipFile, OSError):
        return None
    if not names:
        return None
    names.sort(key=lambda n: (n.count("/"), n.count("\\"), len(n)))
    return names[0].replace("\\", "/")


def handoff_ps1(*, target_dir: Path, package: Path, exe_name: str = "PhoneCtl.exe",
                wait_pids: list[int], data_dir: Path, open_after: bool = True,
                log_name: str = "desktop-update.log") -> str:
    """生成 Windows 更新交接脚本（等旧进程退出 → 关旧壳 → 解包 robocopy 覆盖 → 失败回滚 → 启动新 exe）。"""
    pids = ", ".join(str(int(p)) for p in (wait_pids or [])) or "0"
    open_flag = "1" if open_after else "0"
    return f"""# phonectl 自动更新交接脚本（Windows；`client update --apply` 生成）
$ErrorActionPreference = 'Stop'
$log = {_ps_quote(Path(data_dir) / log_name)}
function Write-Log($m) {{ Add-Content -Path $log -Value ("[" + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + "] " + $m) -Encoding UTF8 }}
Write-Log '== handoff-update (win) start =='
$target = {_ps_quote(target_dir)}
$package = {_ps_quote(package)}
$exeName = {_ps_quote(exe_name)}
$pidList = @({pids})
foreach ($p in $pidList) {{
  if ($p -le 0) {{ continue }}
  $i = 0
  while ((Get-Process -Id $p -ErrorAction SilentlyContinue) -and ($i -lt 120)) {{ Start-Sleep -Milliseconds 500; $i++ }}
}}
# 结束旧的 Electron 窗口进程（否则单实例锁会挡住新版本）
Get-Process -Name 'PhoneCtl' -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 800
$tmp = Join-Path $env:TEMP ('phonectl-update-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tmp -Force | Out-Null
$old = $target + '.old'
try {{
  Expand-Archive -Path $package -DestinationPath $tmp -Force
  $found = Get-ChildItem -Path $tmp -Recurse -Filter $exeName | Where-Object {{ $_.Name -ieq $exeName }} | Select-Object -First 1
  if (-not $found) {{ throw ('exe not found in package: ' + $exeName) }}
  $newRoot = $found.DirectoryName
  if (Test-Path $old) {{ Remove-Item -Recurse -Force $old }}
  if (Test-Path $target) {{ Move-Item -Path $target -Destination $old -ErrorAction Stop }}
  New-Item -ItemType Directory -Path $target -Force | Out-Null
  robocopy $newRoot $target /MIR /R:2 /W:1 /NFL /NDL /NJH /NJS /NC /NS | Out-Null
  if ($LASTEXITCODE -ge 8) {{ throw ('robocopy failed: ' + $LASTEXITCODE) }}
}} catch {{
  Write-Log ('failed: ' + $_.Exception.Message)
  if (Test-Path $old) {{
    if (Test-Path $target) {{ Remove-Item -Recurse -Force $target -ErrorAction SilentlyContinue }}
    Move-Item -Path $old -Destination $target -ErrorAction SilentlyContinue
  }}
  Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
  Write-Log '== handoff-update (win) aborted (rolled back) =='
  exit 1
}}
Remove-Item -Recurse -Force $old -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
Write-Log ('replaced: ' + $target)
if ('{open_flag}' -eq '1') {{ Start-Process -FilePath (Join-Path $target $exeName) }}
Write-Log '== handoff-update (win) done =='
"""


def apply_update_win(package: str | Path, *, data_dir: str | Path, target_dir: Path | None = None,
                     runner: Callable[..., Any] = subprocess.run,
                     spawn: Callable[[list[str]], Any] | None = None,
                     wait_pids: list[int] | None = None, open_after: bool = True) -> dict[str, Any]:
    """Windows 绿色 zip 更新：校验包内有 PhoneCtl.exe → 生成 PowerShell 交接脚本并启动。

    校验失败抛 UpdateError，不动已安装目录（与 macOS 版同口径）。
    """
    pkg = Path(package).expanduser()
    if not pkg.is_file():
        raise UpdateError("package_not_found", f"安装包不存在: {pkg}")
    exe_rel = win_exe_in_zip(pkg)
    if not exe_rel:
        raise UpdateError("no_exe_in_zip", f"更新包里没有 PhoneCtl.exe: {pkg.name}")
    exe_name = exe_rel.rsplit("/", 1)[-1]
    tdir = Path(target_dir).expanduser() if target_dir is not None else current_install_dir()
    if tdir is None:
        raise UpdateError("target_not_writable", "找不到当前安装目录（源码模式请用 --target-dir 指定）")
    try:
        tdir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise UpdateError("target_not_writable", f"安装目录不可用: {tdir}（{exc}）") from exc
    if not os.access(tdir, os.W_OK | os.X_OK):
        raise UpdateError("target_not_writable", f"安装目录不可写: {tdir}")
    data = Path(data_dir)
    data.mkdir(parents=True, exist_ok=True)
    script = data / WIN_HANDOFF_SCRIPT
    text = handoff_ps1(target_dir=tdir, package=pkg, exe_name=exe_name,
                       wait_pids=list(wait_pids or []), data_dir=data, open_after=open_after)
    # PowerShell 5 读非 ASCII 路径需要 BOM（utf-8-sig）
    script.write_text(text, encoding="utf-8-sig")
    sp = spawn or _default_spawn
    proc = sp(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)])
    return {
        "ok": True,
        "script": str(script),
        "target": str(tdir),
        "zip": str(pkg),
        "exe": exe_rel,
        "warnings": ["Windows 版未校验 Authenticode 签名（与 macOS ad-hoc 同策略；未签名时 SmartScreen 可能提示）；"
                     "交接脚本会先结束旧的 PhoneCtl 窗口进程再替换"],
        "pid": getattr(proc, "pid", None),
        "log": str(data / "desktop-update.log"),
    }


def apply_update_package(package: str | Path, *, data_dir: str | Path, current_app: Path | None = None,
                         target_dir: Path | None = None, runner: Callable[..., Any] = subprocess.run,
                         spawn: Callable[[list[str]], Any] | None = None,
                         wait_pids: list[int] | None = None, open_after: bool = True) -> dict[str, Any]:
    """按包类型分派：`.zip` 或 Windows → apply_update_win；否则走 macOS dmg 流程。"""
    if sys.platform == "win32" or str(package).lower().endswith(".zip"):
        return apply_update_win(package, data_dir=data_dir, target_dir=target_dir, runner=runner,
                                spawn=spawn, wait_pids=wait_pids, open_after=open_after)
    return apply_update(package, data_dir=data_dir, current_app=current_app, target_dir=target_dir,
                        runner=runner, spawn=spawn, wait_pids=wait_pids, open_after=open_after)
