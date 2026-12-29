"""环境自检（`phonectl setup --check` 与 HTTP `GET /client/status` 共用一份实现）。

每项：`{name, ok, required, detail, hint, supported, label}`
- `required`：必需项（python / 数据目录可写）失败会让 setup 返回非 0；
- `supported=False`：该平台不支持（非 macOS 的 iOS/PC 相关项），UI 显示灰色「不支持」而不是 ⚠️；
- `hint`：可复制的修复命令（缺 adb/ffmpeg 时才有意义——客户端里它们是内置的）。
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any

from phonectl import bins, platforms

VERSION = "0.1.0"
MIN_PYTHON = (3, 10)


def _is_mac() -> bool:
    """是否 macOS（单独函数便于测试替换，不去 monkeypatch sys.platform）。"""
    return sys.platform == "darwin"


def _is_win() -> bool:
    """是否 Windows（同 `_is_mac`，便于测试替换）。"""
    return sys.platform == "win32"


def _install_hint(win: str, mac: str) -> str:
    """安装提示按平台分支：Windows 给 winget，macOS 保持原来的 brew 文案。"""
    if _is_win():
        return win
    return mac


def _probe_url(url: str, timeout: float = 1.5) -> tuple[bool, str]:
    """探活一个 HTTP 端点（/health 或 /status）。"""
    import urllib.request

    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            code = int(getattr(r, "status", r.getcode()))
            body = r.read(200).decode("utf-8", "replace").strip()
            return 200 <= code < 300, body[:120] or f"HTTP {code}"
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}"


def _tool_check(name: str, label: str, *, env_var: str, hint: str, required: bool = False,
                check: str | None = None) -> dict[str, Any]:
    """工具检查项。`name` 用于查找二进制，`check` 是对外 check 名（如 android_adb）。"""
    cname = check or name
    path = bins.resolve(name)
    if path:
        ver = bins.version_of(name)
        if bins.is_bundled(path):
            detail = f"内置 {name} {ver}".strip() if ver else f"内置 {name}"
        else:
            detail = f"系统 {name} {ver} ({path})".strip() if ver else f"系统 {name} ({path})"
        return _item(cname, True, detail, required=required, hint="", label=label)
    env_path = os.environ.get(env_var, "")
    detail = f"未安装（{env_var}={env_path}）" if env_path else "未安装"
    return _item(cname, False, detail, required=required, hint=hint, label=label)


def _item(name: str, ok: bool, detail: str, *, required: bool = False, hint: str = "",
          supported: bool = True, label: str = "") -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "required": bool(required), "detail": str(detail),
            "hint": hint, "supported": bool(supported), "label": label or name}



def _meipass_dir() -> Path | None:
    import sys

    base = getattr(sys, "_MEIPASS", None)
    return Path(base) if base else None


def _find_node() -> str:
    """找 node：内置（assets/bin/node）→ PATH → homebrew / nvm / volta 常见位置（Finder 启动 PATH 很窄）。"""
    try:
        from phonectl import bins as _bins

        hit = _bins.resolve("node")
        if hit:
            return hit
    except Exception:  # noqa: BLE001
        pass
    hit = shutil.which("node")
    if hit:
        return hit
    cands: list[Path] = [Path("/opt/homebrew/bin/node"), Path("/usr/local/bin/node"),
                         Path.home() / ".volta" / "bin" / "node"]
    nvm = Path.home() / ".nvm" / "versions" / "node"
    if nvm.is_dir():
        cands += sorted(nvm.glob("*/bin/node"), reverse=True)
    for c in cands:
        if c.is_file() and os.access(c, os.X_OK):
            return str(c)
    return ""

def _iphone_coredevice_ready_check() -> dict[str, Any] | None:
    """连着的 USB iPhone 是否具备 CoreDevice 的两个前提：DDI 已挂载 + 开发者模式已开。

    没有 iPhone 连着时返回 None（不占一行）。子进程查询结果按设备缓存 15s（见 coredevice_ddi），
    不会让每次 /client/status 都起子进程。新电脑/新手机/手机重启后 DDI 是未挂载的，
    这时设备卡只会显示 `CoreDevice status 失败: coredevice_error(1): ...`，这里提前给出原因和命令。
    """
    try:
        from phonectl.devices import coredevice_ddi as ddi

        devs = ddi.attached_iphones()
    except Exception:  # noqa: BLE001
        return None
    if not devs:
        return None
    d = devs[0]
    st = ddi.probe(d["udid"])
    name = str(d.get("name") or d["udid"])
    ios = str(d.get("ios_version") or "")
    who = f"{name}（iOS {ios}）" if ios else name
    ddi_ok, dev_ok = st.get("ddi_mounted"), st.get("developer_mode")

    problems: list[str] = []
    hints: list[str] = []
    if ddi_ok is False:
        problems.append("DeveloperDiskImage 未挂载")
        hints.append("手动挂载：phonectl pmd3 -- mounter auto-mount（联网；点设备卡时也会自动挂）")
    if dev_ok is False:
        problems.append("开发者模式未开启")
        hints.append("iPhone：设置 → 隐私与安全性 → 开发者模式 → 打开并重启"
                     "（没看到开关先跑 phonectl pmd3 -- amfi reveal-developer-mode）")
    if ddi_ok is None and dev_ok is None:
        # 查不到（设备锁屏/没点「信任此电脑」/USB 异常）
        return _item("coredevice_ready", False, f"{who}：读不到 CoreDevice 状态（未解锁或未信任此电脑？）",
                     hint="解锁 iPhone、点「信任此电脑」并重新插拔 USB 后点「重新检测」",
                     label="iPhone CoreDevice 就绪")

    if problems:
        ver = st.get("ddi_version")
        extra = f" · DDI {ver}" if (ddi_ok and ver) else ""
        return _item("coredevice_ready", False, f"{who}：" + "、".join(problems) + extra,
                     hint="；".join(hints), label="iPhone CoreDevice 就绪")
    ver = st.get("ddi_version")
    detail = f"{who}：DDI 已挂载" + (f" {ver}" if ver else "") + " · 开发者模式已开"
    return _item("coredevice_ready", True, detail, label="iPhone CoreDevice 就绪")


def collect_checks(cfg: Any, *, vision_url: str = "", probe_wda: bool = True,
                   probe_vision: bool = True) -> dict[str, Any]:
    """收集环境自检项。只读（不建目录、不下载）；只对连着 USB 的 iPhone 起只读 pmd3 查询。"""
    checks: list[dict[str, Any]] = []
    data_dir = Path(getattr(cfg, "data_root", platforms.data_root()))

    # 1) Python
    ver = tuple(sys.version_info[:3])
    checks.append(_item("python", ver >= MIN_PYTHON, f"{ver[0]}.{ver[1]}.{ver[2]}",
                        required=True, label="Python ≥ 3.10"))

    # 2) 数据目录可写（不创建）
    try:
        if data_dir.exists():
            writable = os.access(data_dir, os.W_OK)
        else:
            parent = data_dir.parent if data_dir.parent.exists() else Path.home()
            writable = os.access(parent, os.W_OK)
    except OSError:
        writable = False
    checks.append(_item("data_dir_writable", bool(writable), str(data_dir),
                        required=True, label="数据目录可写"))

    # 3) 内置优先的工具
    checks.append(_tool_check("adb", "Android adb", env_var="PHONECTL_ADB", check="android_adb",
                              hint=_install_hint("winget install -e --id Google.PlatformTools",
                                                 "brew install --cask android-platform-tools")))
    checks.append(_tool_check("ffmpeg", "ffmpeg（投屏解码）", env_var="PHONECTL_FFMPEG",
                              hint=_install_hint("winget install -e --id Gyan.FFmpeg",
                                                 "brew install ffmpeg")))

    # 4) scrcpy-server（不触发下载）
    from phonectl.devices import scrcpy_stream as ss

    scrcpy = ss.locate_server_file(data_dir)
    if scrcpy is None:
        scrcpy_detail, scrcpy_ok = "未找到（首次投屏时才会下载，或把文件放到数据目录）", False
    else:
        scrcpy_detail = f"内置 {scrcpy}" if "assets" in str(scrcpy) or "third_party" in str(scrcpy) else str(scrcpy)
        scrcpy_ok = True
    checks.append(_item("scrcpy_server", scrcpy_ok, scrcpy_detail,
                        hint="打包后应内置；源码模式首次投屏自动下载", label="scrcpy-server"))

    # 5) 平台可用性
    is_mac = _is_mac()
    xcrun = shutil.which("xcrun") if is_mac else None
    checks.append(_item("ios_xcrun", bool(xcrun) if is_mac else False,
                        (xcrun or "未安装（需 Xcode Command Line Tools）") if is_mac else "仅 macOS 支持",
                        hint="" if is_mac else "", supported=is_mac, label="iOS xcrun"))
    xcodebuild = shutil.which("xcodebuild") if is_mac else None
    checks.append(_item("xcodebuild", bool(xcodebuild),
                        (xcodebuild or "未安装（App Store 装 Xcode；只有 iPhone 走 WDA 才需要，CoreDevice 不需要）") if is_mac else "仅 macOS 支持",
                        hint="App Store 安装 Xcode（iPhone 走 WDA 才需要；CoreDevice 路线不需要）" if is_mac else "",
                        supported=is_mac, label="Xcode"))
    iphone_use = Path(getattr(cfg, "iphone_use_dir", Path.home() / "iPhone-use"))
    _cdir = _meipass_dir()
    _iu_bundled = bool(_cdir) and str(_cdir) in str(iphone_use)
    _iu_detail = (("内置 " if _iu_bundled else "") + str(iphone_use)) if iphone_use.is_dir() else f"未找到 {iphone_use}"
    checks.append(_item("iphone_use", iphone_use.is_dir() if is_mac else False,
                        _iu_detail if is_mac else "仅 macOS 支持",
                        hint="WDA 路线：装 Xcode（首次要编译/签名 WDA）；不想装 Xcode 用内置 CoreDevice（pymobiledevice3）" if is_mac else "",
                        supported=is_mac, label="iPhone-use（WDA）"))

    # 6) WDA / 视觉服务探活
    wda_url = os.environ.get("PHONECTL_WDA_URL", "http://127.0.0.1:18110").rstrip("/")
    if not is_mac:
        checks.append(_item("wda", False, "仅 macOS 支持", supported=False, label="WDA"))
    elif probe_wda:
        wda_ok, wda_detail = _probe_url(wda_url + "/status")
        checks.append(_item(
            "wda", wda_ok, wda_detail if wda_ok else f"{wda_url} 不可达（iOS 可选）",
            hint="" if wda_ok else ("点设备卡「WDA 修复引导」按步骤处理（解锁并保持亮屏 / 在 iPhone 信任开发者证书："
                                    "设置→通用→VPN与设备管理 / 签名过期点「重新构建并启动」或运行 `phonectl repair --rebuild`）"),
            label="WDA"))
    else:
        checks.append(_item("wda", False, f"{wda_url}（未探测）", label="WDA"))

    if vision_url:
        if probe_vision:
            v_ok, v_detail = _probe_url(vision_url.rstrip("/") + "/health")
            checks.append(_item("vision", v_ok, v_detail if v_ok else f"{vision_url} 不可达", label="视觉服务"))
        else:
            checks.append(_item("vision", False, f"{vision_url}（未探测）", label="视觉服务"))
    else:
        _embed_ok, _embed_reason = False, ""
        try:
            from phonectl import embedded_vision

            _embed_ok, _embed_reason = embedded_vision.should_embed(cfg)
        except Exception:  # noqa: BLE001
            pass
        if _embed_ok:
            checks.append(_item("vision", True, f"内置 RapidOCR + YOLOX（serve 自启 127.0.0.1:{embedded_vision.vision_port()}；{_embed_reason}）",
                                label="视觉服务"))
        else:
            checks.append(_item("vision", False, "未配置（可选，设置 PHONECTL_VISION_URL）", label="视觉服务"))

    # 5b) Web CDP（Electron 壳自带远程调试端口；或用户自己开 Chrome --remote-debugging-port）
    web_url = (os.environ.get("PHONECTL_WEB_CDP_URL") or "").strip()
    if web_url:
        w_ok, _w_detail = _probe_url(web_url.rstrip("/") + "/json/version")
        checks.append(_item("web_cdp", w_ok, f"{web_url} {'可连' if w_ok else '不可达（Web 自动化可选）'}", label="Web CDP"))
    else:
        checks.append(_item("web_cdp", False, "未配置（可选：Electron 壳自带 CDP，或 Chrome 开 --remote-debugging-port）", label="Web CDP"))

    node = _find_node()
    node_detail = node or "未安装（host-js / Agent 会话页可选）"
    if node:
        try:
            from phonectl import bins as _bins

            if _bins.is_bundled(node):
                node_detail = f"内置 {node}"
        except Exception:  # noqa: BLE001
            pass
    checks.append(_item("node", bool(node), node_detail,
                        hint=_install_hint("winget install -e --id OpenJS.NodeJS.LTS", "brew install node"),
                        label="Node.js"))

    # 6b) iPhone CoreDevice（pymobiledevice3；无需 Xcode）
    try:
        from phonectl import pmd3 as _pmd3

        cd_ok = _pmd3.available()
        cd_ver = _pmd3.version()
        cd_bundled = _pmd3.is_bundled() if cd_ok else False
    except Exception:  # noqa: BLE001
        cd_ok, cd_ver, cd_bundled = False, "", False
    if cd_ok:
        cd_detail = (("内置 " if cd_bundled else "") + f"pymobiledevice3 {cd_ver}").strip()
    else:
        cd_detail = "未安装（iPhone CoreDevice 需要 pymobiledevice3）"
    if _is_win():
        # Windows 版 iPhone 自动化（M4.6）尚未提供：显式标「不支持」，不诱导用户装 pymobiledevice3
        checks.append(_item("coredevice", False, "Windows 暂不支持 iPhone 自动化（后续版本提供）",
                            supported=False, label="iPhone CoreDevice"))
    else:
        checks.append(_item("coredevice", cd_ok, cd_detail,
                            hint="源码模式 pip install '.[ios-hid]'；打包版应内置", label="iPhone CoreDevice"))
        # 6c) 连着的 USB iPhone 的 CoreDevice 前提：DDI 已挂载 + 开发者模式已开
        # （新电脑/新手机/手机重启后 DDI 是未挂载的；不检查的话只会看到 coredevice_error）
        if cd_ok:
            ready = _iphone_coredevice_ready_check()
            if ready is not None:
                checks.append(ready)

    # 7) 打包资源完整性 + 运行模式
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        web_index = Path(meipass) / "web" / "index.html"
        checks.append(_item("bundled_assets", web_index.is_file(),
                            f"web/index.html {'已内置' if web_index.is_file() else '缺失'}",
                            label="内置前端资源"))
        checks.append(_item("client_mode", True, f"打包运行时 v{VERSION}", label="运行模式"))
    else:
        checks.append(_item("bundled_assets", True, "源码模式（web/ 从仓库读取）", label="内置前端资源"))
        checks.append(_item("client_mode", True, f"源码/仓库模式 v{VERSION}", label="运行模式"))

    required_ok = all(c["ok"] for c in checks if c["required"])
    missing = [c["name"] for c in checks if not c["ok"] and c["supported"]]
    unsupported = [c["name"] for c in checks if not c["supported"]]
    return {
        "ok": bool(required_ok),
        "checks": checks,
        "summary": {"missing": missing, "unsupported": unsupported,
                    "version": VERSION, "platform": sys.platform, "frozen": bool(meipass)},
    }
