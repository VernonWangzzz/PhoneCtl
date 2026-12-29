"""iPhone WDA 修复引导：把「为什么连不上 + 用户下一步该做什么」讲清楚（纯函数，便于单测）。

数据来源（全部只读）：
- `<iphone_use_state>/config.json`：WDA 配置（udid/team_id/bundle_id/source_dir/local_port）；
- `<iphone_use_state>/jobs/*.json`：iPhone-use SetupManager 的最近任务（state/error/log_path）；
- WDA `GET /status` 探活（可注入 probe 便于测试）；
- 环境：xcodebuild / node / npm 是否可见（`shutil.which`）。

诊断码：
  ok / wda_starting / wda_unreachable / profile_untrusted / device_not_registered / xcode_missing /
  node_missing / not_configured / device_busy / phone_locked / unsupported
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

Probe = Callable[[str, float], tuple[bool, str]]

REDACT_LIMIT = 1200


def default_state_dir(cfg: Any) -> Path:
    p = getattr(cfg, "iphone_use_state", None)
    if p:
        return Path(p)
    return Path.home() / ".local" / "share" / "iphone-use"


def resolve_state_dir(cfg: Any, device_id: str = "") -> Path:
    """每台 iPhone 的 iPhone-use state 目录。

    主设备用 `cfg.iphone_use_state`（默认 ~/.local/share/iphone-use）；
    额外设备由 MultiWdaDriver 准备在 `<data_root>/iphone-use-devices/<udid>/`
    （独立 config.json/local_port/jobs/logs）——诊断必须看该设备自己的 state，否则会误读主设备端口。
    """
    base = default_state_dir(cfg)
    if device_id:
        per = Path(getattr(cfg, "data_root", "")) / "iphone-use-devices" / device_id
        if (per / "config.json").is_file():
            return per
        if per.is_dir():
            return per
    return base


def wda_url(cfg: Any, config: dict[str, Any] | None = None) -> str:
    env = (os.environ.get("PHONECTL_WDA_URL") or "").strip()
    if env:
        return env.rstrip("/")
    port = 18110
    try:
        if config and config.get("local_port"):
            port = int(config["local_port"])
    except (TypeError, ValueError):
        port = 18110
    return f"http://127.0.0.1:{port}"


def _probe_status(url: str, timeout: float = 1.5) -> tuple[bool, str]:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/status", timeout=timeout) as r:  # noqa: S310
            body = r.read(400).decode("utf-8", "replace")
            return (200 <= int(getattr(r, "status", 200)) < 300), f"HTTP {getattr(r, 'status', '?')} {body[:120]}"
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


def read_config(state_dir: Path) -> dict[str, Any]:
    try:
        data = json.loads((state_dir / "config.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _tail(path: str | Path, limit: int = REDACT_LIMIT) -> str:
    try:
        t = Path(path).read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return ""
    return t.strip()[-limit:]


def last_job(state_dir: Path, udid: str = "") -> dict[str, Any] | None:
    """最近一条 iPhone-use setup 任务（按 created_at 倒序；只看 mtime 最新的 80 个文件，避免扫全量）。"""
    jobs_dir = state_dir / "jobs"
    if not jobs_dir.is_dir():
        return None
    try:
        files = sorted((p for p in jobs_dir.iterdir() if p.suffix == ".json"),
                       key=lambda p: p.stat().st_mtime, reverse=True)[:80]
    except OSError:
        return None
    best: dict[str, Any] | None = None
    best_key = ""
    any_best: dict[str, Any] | None = None
    any_key = ""
    for p in files:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(d, dict) or not d.get("id"):
            continue
        key = str(d.get("created_at") or "")
        if any_best is None or key > any_key:
            any_best, any_key = d, key
        cfg = d.get("config") or {}
        if udid and cfg.get("udid") and str(cfg["udid"]) != str(udid):
            continue
        if best is None or key > best_key:
            best, best_key = d, key
    # 优先本设备的任务；设备 id 与 state 配置不一致（如测试/别名）时回退到最近一条任务
    best = best or any_best
    if best is None:
        return None
    log_path = best.get("log_path") or str(jobs_dir.parent / "logs" / (str(best.get("id")) + ".log"))
    out = {
        "id": best.get("id"),
        "action": best.get("action"),
        "state": best.get("state"),
        "created_at": best.get("created_at"),
        "completed_at": best.get("completed_at"),
        "error": str(best.get("error") or "")[:400],
        "log_path": str(log_path),
        "log_tail": _tail(log_path) if Path(str(log_path)).is_file() else "",
    }
    return out


def _classify_error(text: str) -> str:
    low = (text or "").lower()
    if any(k in low for k in ("invalid code signature", "profile has not been explicitly trusted",
                             "not been explicitly trusted", "inadequate entitlements",
                             "applicationverificationfailed", "unable to launch")):
        return "profile_untrusted"
    if any(k in low for k in ("is not registered to your team", "not registered to your team",
                              "doesn't include the currently selected device",
                              "does not include the currently selected device",
                              "provisioning profile", "requires a provisioning profile")):
        return "device_not_registered"
    if any(k in low for k in ("full xcode is required", "xcode-select", "not a developer tool",
                              "unable to find utility", "requires xcode")):
        return "xcode_missing"
    if any(k in low for k in ("install node.js", "requires node.js", "node.js and npm", "npm not found",
                              "unsupported node", "node version")):
        return "node_missing"
    if any(k in low for k in ("already in use", "device_busy", "occupied", "被另一个会话占用")):
        return "device_busy"
    if any(k in low for k in ("phone_locked", "iphone 已锁屏", "locked")):
        return "phone_locked"
    return "job_failed"


_TEXT: dict[str, dict[str, Any]] = {
    "ok": {
        "title": "WDA 已连接",
        "detail": "iPhone 画面流通道正常。",
        "steps": [],
        "actions": ["refresh"],
    },
    "wda_starting": {
        "title": "WDA 正在启动…",
        "detail": "iPhone-use 正在部署/启动 WebDriverAgent（约 10–40 秒）。",
        "steps": [
            "保持 iPhone 解锁并亮屏，不要拔线",
            "几秒后点「刷新诊断」；如果超过 1 分钟还在启动，点「重新构建并启动 WDA」",
        ],
        "actions": ["refresh"],
    },
    "profile_untrusted": {
        "title": "iPhone 还没有信任 WDA 的开发者证书",
        "detail": "设备拒绝启动 WDA（invalid code signature / profile not explicitly trusted）。"
                  "这是手机端的证书信任或 7 天签名过期问题，不是客户端包的问题。",
        "steps": [
            "解锁 iPhone 并保持亮屏（设置 → 显示与亮度 → 自动锁定 → 永不）",
            "在 iPhone 上：设置 → 通用 → VPN 与设备管理 → 开发者 App / Apple Development: … → 点「信任」",
            "回到电脑点「重试连接」",
            "如果签名已过期（免费 Apple ID 每 7 天）：点「重新构建并启动 WDA」（约 1–3 分钟），或终端执行 phonectl repair --rebuild",
            "仍不行：点「刷新诊断」看下方最近一次 WDA 任务日志，或把日志路径发给维护者",
            "不想折腾签名：内置 CoreDevice（免 Xcode）可截图/查设备信息：phonectl pmd3 -- developer core-device screen-capture screenshot shot.png（设备墙实时画面流仍走 WDA）",
        ],
        "actions": ["retry", "rebuild", "refresh", "copy_cmd"],
    },
    "device_not_registered": {
        "title": "这台 iPhone 没有注册到你的 Apple 开发团队（WDA 签不出来）",
        "detail": "xcodebuild 报错：设备未注册到团队 / Provisioning profile 不包含这台设备，"
                  "所以不能给它签名 WDA。这台设备应该走内置 CoreDevice 路线（免 Xcode、免签名）。",
        "steps": [
            "不用 WDA：内置 CoreDevice 会自动兜底这台设备（设备卡驱动显示 CoreDevice，可截图 + 点按/滑动/Home/启动 App）",
            "确认 CoreDevice 生效：设备卡 ⋯ 菜单 / 看驱动标签是否为 CoreDevice；不行就重启 PhoneCtl（会自动重新识别）",
            "注意：CoreDevice 在 iOS 26 不支持 HID 输入文字（iOS 27+ 才支持 type）；需要输入文字再考虑注册设备",
            "如果要走 WDA：让团队管理员在 Apple Developer → Certificates, IDs & Profiles → Devices 注册这台设备 "
            "（把 UDID 发给他，点「复制设备 UDID」），注册后点「重新构建并启动 WDA」",
        ],
        "actions": ["refresh", "copy_udid"],
    },
    "xcode_missing": {
        "title": "缺少 Xcode（WDA 首次构建/重签需要）",
        "detail": "未找到可用的 xcodebuild。",
        "steps": [
            "App Store 安装 Xcode（约 10GB），打开一次并接受协议",
            "终端执行：sudo xcode-select -s /Applications/Xcode.app/Contents/Developer",
            "点「重试连接」；首次需要点「重新构建并启动 WDA」编译签名 WDA",
            "只想要 iPhone 截图/操作不想装 Xcode：用内置 CoreDevice（phonectl pmd3 -- developer core-device …）",
        ],
        "actions": ["retry", "rebuild", "refresh", "copy_cmd"],
    },
    "node_missing": {
        "title": "缺少 Node.js / npm（WDA 的 USB 转发需要）",
        "detail": "iPhone-use 用 node + appium-ios-device 做 USB 端口转发，需要 Node.js 20.19+/22.12+/24+ 且带 npm。",
        "steps": [
            "安装 Node.js（含 npm）：nvm install 22 或 https://nodejs.org 官方安装包",
            "重开 PhoneCtl（让新的 PATH 生效），点「重试连接」",
            "或改用内置 CoreDevice（不需要 Node/npm）：phonectl pmd3 -- developer core-device …",
        ],
        "actions": ["retry", "refresh"],
    },
    "not_configured": {
        "title": "iPhone-use 还没有配置这台设备",
        "detail": "没有找到这台 iPhone 的 WDA 配置（udid/team_id/bundle_id）。",
        "steps": [
            "插好数据线、解锁 iPhone，并在手机弹窗点「信任此电脑」",
            "首次使用需要在 iPhone-use 里完成设备配置（Apple 开发团队 team_id、WDA bundle_id、WDA 源码目录），"
            "配置保存在 ~/.local/share/iphone-use/config.json（或 IPHONE_USE_STATE 指定目录）",
            "配置好后点「重试连接」；首次点「重新构建并启动 WDA」编译签名 WDA",
        ],
        "actions": ["retry", "rebuild", "refresh"],
    },
    "device_busy": {
        "title": "iPhone 正被另一个会话占用",
        "detail": "iPhone-use 同一台设备一次只能一个会话使用。",
        "steps": [
            "关掉其它正在操作这台 iPhone 的会话（另一个 PhoneCtl / ios-ctl / iPhone Use 进程）",
            "回到这里点「重试连接」",
        ],
        "actions": ["retry", "refresh"],
    },
    "phone_locked": {
        "title": "iPhone 已锁屏",
        "detail": "锁屏不是 WDA 坏了，解锁即可。",
        "steps": [
            "解锁 iPhone 并保持亮屏（设置 → 显示与亮度 → 自动锁定 → 永不）",
            "点「重试连接」",
        ],
        "actions": ["retry", "refresh"],
    },
    "wda_unreachable": {
        "title": "WDA 尚未启动（18110 不可达）",
        "detail": "iPhone-use 的 WebDriverAgent 服务没有响应。",
        "steps": [
            "确认 iPhone 已解锁、保持亮屏并连接数据线，手机弹窗点「信任」",
            "点「重试连接」让客户端自动启动 WDA",
            "若仍失败：点「重新构建并启动 WDA」（约 1–3 分钟），或终端执行 phonectl repair --rebuild",
            "检查 iPhone 是否已信任开发者证书：设置 → 通用 → VPN 与设备管理",
            "下方「最近一次 WDA 任务」有报错日志；也可看 ~/Library/Application Support/phone-ctl/pua-server-*.log",
        ],
        "actions": ["retry", "rebuild", "refresh", "copy_cmd"],
    },
    "job_failed": {
        "title": "WDA 启动失败",
        "detail": "最近一次 iPhone-use 启动任务失败，具体原因见下方日志。",
        "steps": [
            "看下方「最近一次 WDA 任务」的错误与日志尾部",
            "解锁 iPhone 并确认已信任开发者证书（设置 → 通用 → VPN 与设备管理）",
            "点「重新构建并启动 WDA」重试（约 1–3 分钟）",
            "或终端执行 phonectl repair --rebuild 并查看 ~/.local/share/iphone-use/logs 最新日志",
        ],
        "actions": ["retry", "rebuild", "refresh", "copy_cmd"],
    },
    "unsupported": {
        "title": "当前平台不支持 WDA 路线",
        "detail": "WDA（xcodebuild + iPhone-use）只在 macOS 上可用。",
        "steps": ["其它平台可用 Android / Web 设备；iPhone 走 CoreDevice 路线（见 docs/windows.md）"],
        "actions": ["refresh"],
    },
}

_ACTION_LABELS = {
    "retry": "重试连接",
    "rebuild": "重新构建并启动 WDA（约 1–3 分钟）",
    "refresh": "刷新诊断",
    "copy_cmd": "复制命令 phonectl repair --rebuild",
    "copy_udid": "复制设备 UDID",
}


def diagnose(cfg: Any, *, device_id: str = "", probe: Probe | None = None, state_dir: Path | None = None,
             is_mac: bool | None = None) -> dict[str, Any]:
    """诊断 iPhone WDA 连接状态，返回 {ok, code, title, detail, steps, actions, config, last_job, ...}。"""
    sd = Path(state_dir) if state_dir else resolve_state_dir(cfg, device_id)
    config = read_config(sd)
    udid = device_id or str(config.get("udid") or "")
    url = wda_url(cfg, config)
    mac = (sys.platform == "darwin") if is_mac is None else is_mac
    pr = probe or _probe_status
    reachable, probe_detail = (False, "")
    if mac:
        reachable, probe_detail = pr(url, 1.5)
    job = last_job(sd, udid=udid) if sd.exists() else None

    configured = bool(config.get("udid")) and bool(
        config.get("team_id") or config.get("source_dir") or config.get("bundle_id"))
    xcodebuild = shutil.which("xcodebuild")
    node_ok = bool(shutil.which("node"))
    npm_ok = bool(shutil.which("npm"))

    if not mac:
        code = "unsupported"
    elif reachable:
        code = "ok"
    elif not configured:
        code = "not_configured"
    elif job and str(job.get("state")) in ("queued", "running"):
        code = "wda_starting"
    else:
        text = " ".join([str((job or {}).get("error") or ""), str((job or {}).get("log_tail") or "")])
        cls = _classify_error(text) if job else "wda_unreachable"
        if cls == "job_failed":
            # 环境缺失优先给更具体的引导
            if not xcodebuild:
                cls = "xcode_missing"
            elif not (node_ok and npm_ok):
                cls = "node_missing"
            else:
                cls = "job_failed"
        code = cls

    tpl = _TEXT[code]
    out: dict[str, Any] = {
        "ok": code == "ok",
        "code": code,
        "title": tpl["title"],
        "detail": tpl["detail"],
        "steps": list(tpl["steps"]),
        "actions": [{"id": a, "label": _ACTION_LABELS[a]} for a in tpl["actions"]],
        "device_id": device_id or str(config.get("udid") or ""),
        "wda_url": url,
        "wda_reachable": bool(reachable),
        "probe_detail": probe_detail[:160],
        "configured": bool(configured),
        "config": {k: config.get(k) for k in ("udid", "team_id", "bundle_id", "source_dir", "local_port") if k in config},
        "state_dir": str(sd),
        "env": {"xcodebuild": bool(xcodebuild), "node": node_ok, "npm": npm_ok},
        "last_job": job,
        "command": "phonectl repair --rebuild",
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    return out
