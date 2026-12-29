"""运行时配置。默认全部本地，只绑 127.0.0.1。"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path


def _data_root() -> Path:
    raw = os.environ.get("PHONECTL_DATA")
    if raw:
        return Path(raw).expanduser()
    from phonectl import platforms

    return platforms.data_root()


def _asset_dir(name: str, env_key: str, data_root: Path) -> Path:
    """templates/profiles 默认放 cwd；cwd 只读（如 Finder 启动 cwd=/）时回落到数据目录。

    优先级：显式环境变量 > cwd/<name>（可写才用）> <data_root>/<name>。
    """
    env = os.environ.get(env_key)
    if env:
        return Path(env).expanduser()
    if _bundle_dir() is not None:
        # 冻结态（.app / exe）：不看 cwd（Finder 启动是 /，终端里可能正好在仓库里），统一落数据目录，
        # 由 Config.__post_init__ 把包内默认 profiles/templates 铺过去。
        return data_root / name
    cwd = Path.cwd()
    try:
        if os.access(cwd, os.W_OK):
            return cwd / name
    except OSError:
        pass
    return data_root / name


def _bundle_dir() -> Path | None:
    """PyInstaller 冻结态的资源根（sys._MEIPASS）；源码模式返回 None。"""
    import sys

    base = getattr(sys, "_MEIPASS", None)
    return Path(base) if base else None


def _seed_from_bundle(name: str, dest: Path) -> None:
    """冻结态：把随包默认的 <name>/ 文件补拷进可写数据目录（不覆盖已有同名文件）。

    Electron / 原生壳从 Finder 启动时 cwd=/ 不可写，profiles/templates 会落到数据目录；
    包里默认的 flows/profiles（如 flows.json）必须先铺进去，面板才不是 400。
    """
    b = _bundle_dir()
    if b is None:
        return
    src = b / name
    if not src.is_dir():
        return
    try:
        dest.mkdir(parents=True, exist_ok=True)
        for root, _dirs, files in os.walk(src):
            rel = Path(root).relative_to(src)
            (dest / rel).mkdir(parents=True, exist_ok=True)
            for f in files:
                target = dest / rel / f
                if not target.exists():
                    shutil.copyfile(Path(root) / f, target)
    except OSError:
        pass


def _default_iphone_use_dir() -> Path:
    """iPhone-use（WDA MCP，纯 Python 服务器）目录：环境变量 > 冻结态随包/数据目录 > 源码默认桌面仓库。"""
    env = os.environ.get("IPHONE_USE_DIR")
    if env:
        return Path(env).expanduser()
    b = _bundle_dir()
    if b is not None:
        cand = b / "iphone-use"
        if (cand / "server" / "iphone_use.py").is_file():
            return cand
        return _data_root() / "iphone-use"
    return Path.home() / "iPhone-use"


def _default_app_repo() -> str:
    """RN 工程目录（Metro 用）：默认空，只有显式设 PHONECTL_APP_REPO 才用外部路径。"""
    env = os.environ.get("PHONECTL_APP_REPO")
    if env:
        return env
    if _bundle_dir() is not None:
        return str(_data_root() / "app-repo")
    return ""


@dataclass
class Config:
    http_port: int = field(default_factory=lambda: int(os.environ.get("PHONECTL_HTTP_PORT", "8840")))
    mcp_port: int = field(default_factory=lambda: int(os.environ.get("PHONECTL_MCP_PORT", "8841")))
    host: str = field(default_factory=lambda: os.environ.get("PHONECTL_HOST", "127.0.0.1"))
    token: str = field(default_factory=lambda: os.environ.get("PHONECTL_TOKEN", ""))
    script_key: str = field(default_factory=lambda: os.environ.get("PHONECTL_SCRIPT_KEY", ""))
    vision_url: str = field(default_factory=lambda: os.environ.get("PHONECTL_VISION_URL", ""))
    data_root: Path = field(default_factory=_data_root)
    templates_dir: Path = field(default=None)  # type: ignore[assignment]
    profiles_dir: Path = field(default=None)  # type: ignore[assignment]
    iphone_use_dir: Path = field(default_factory=_default_iphone_use_dir)
    iphone_use_state: Path = field(
        default_factory=lambda: Path(
            os.environ.get("IPHONE_USE_STATE") or (Path.home() / ".local" / "share" / "iphone-use")
        )
    )
    ios_stream_quality: str = field(
        default_factory=lambda: os.environ.get("PHONECTL_IOS_STREAM_QUALITY", "fast")
    )
    android_stream: bool = field(
        default_factory=lambda: os.environ.get("PHONECTL_ANDROID_STREAM", "1") != "0"
    )
    android_stream_bitrate: int = field(
        default_factory=lambda: int(os.environ.get("PHONECTL_ANDROID_STREAM_BITRATE", "4000000"))
    )
    android_stream_backend: str = field(
        default_factory=lambda: os.environ.get("PHONECTL_ANDROID_STREAM_BACKEND", "scrcpy")
    )
    perceive: list[str] = field(default_factory=lambda: ["tree", "ocr", "template"])
    min_confidence: float = 0.55
    retention_days: int = field(
        default_factory=lambda: int(os.environ.get("PHONECTL_RETENTION_DAYS", "30"))
    )
    metro_port: int = field(
        default_factory=lambda: int(os.environ.get("PHONECTL_METRO_PORT", "8081"))
    )
    stream_fps: float = field(
        default_factory=lambda: float(os.environ.get("PHONECTL_STREAM_FPS", "15"))
    )
    app_repo: str = field(default_factory=_default_app_repo)
    metro_bundles: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            b.strip()
            for b in os.environ.get("PHONECTL_METRO_BUNDLES", "").split(",")
            if b.strip()
        )
    )
    vlm_enabled: bool = field(
        default_factory=lambda: os.environ.get("PHONECTL_VLM_ENABLED", "0") == "1"
    )
    vlm_max_calls: int = field(
        default_factory=lambda: int(os.environ.get("PHONECTL_VLM_MAX_CALLS", "5"))
    )
    wda_rebuild_cooldown_s: float = field(
        default_factory=lambda: float(os.environ.get("PHONECTL_WDA_REBUILD_COOLDOWN_S", "21600"))
    )
    wda_rebuild_timeout_s: float = field(
        default_factory=lambda: float(os.environ.get("PHONECTL_WDA_REBUILD_TIMEOUT_S", "300"))
    )

    @property
    def runs_dir(self) -> Path:
        return self.data_root / "runs"

    def __post_init__(self) -> None:
        data_root = Path(self.data_root)
        if self.templates_dir is None:
            self.templates_dir = _asset_dir("templates", "PHONECTL_TEMPLATES_DIR", data_root)
        if self.profiles_dir is None:
            self.profiles_dir = _asset_dir("profiles", "PHONECTL_PROFILES_DIR", data_root)
        # 冻结态首次运行：把包内默认 profiles/templates 铺到数据目录（已有文件不动）
        if _bundle_dir() is not None:
            for nm, d in (("templates", Path(self.templates_dir)), ("profiles", Path(self.profiles_dir))):
                if d == data_root / nm:
                    _seed_from_bundle(nm, d)

    def ensure_dirs(self) -> None:
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.templates_dir.mkdir(parents=True, exist_ok=True)
        self.profiles_dir.mkdir(parents=True, exist_ok=True)


def default_config() -> Config:
    return Config()
