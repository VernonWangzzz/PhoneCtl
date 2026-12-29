#!/usr/bin/env python3
"""phone-ctl Android Agent 打包变体：自定义应用名 / 包名 / 图标 / 版本号。

用法（在仓库任意位置）：
  python3 packaging/android/make_variant.py \
      --name "工作室助手" --app-id com.example.studio.agent \
      --icon /path/to/icon.png --version-name 1.2.3 --token <PHONECTL_TOKEN> \
      [--ws-url ws://127.0.0.1:8840/agent/v2/ws] [--out dist] [--icon-only-build]

说明：
- 通过 Gradle -P 属性覆盖 applicationId / app_name / versionName / versionCode；
- 图标用 Pillow 生成 5 档 mipmap（mdpi..xxxhdpi），临时替换 app/src/main/res/mipmap-*/ic_launcher.png，
  构建结束（含失败）自动恢复默认图标；
- 产物复制为 <out>/<app-id>-<version-name>-debug.apk（debug 签名，便于直接安装验收）。
- 自定义包名的 Agent 在设备上是独立 App；若要接入控制面，记得用 adb reverse/自定义 ws-url，
  并注意同一设备 ANDROID_ID 相同会导致 Agent 设备 id 相同（多开请配合控制面或使用不同设备）。
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

try:
    from PIL import Image, ImageDraw
except Exception as exc:  # noqa: BLE001
    print(f"✘ 需要 Pillow：{exc}", file=sys.stderr)
    raise SystemExit(2)

ROOT = Path(__file__).resolve().parents[2]
ANDROID_DIR = ROOT / "agents" / "android"
APP_DIR = ANDROID_DIR / "app"
RES_DIR = APP_DIR / "src" / "main" / "res"
ICON_SIZES = [("mdpi", 48), ("hdpi", 72), ("xhdpi", 96), ("xxhdpi", 144), ("xxxhdpi", 192)]
APP_ID_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+$")


def find_gradle() -> str:
    env = os.environ.get("GRADLE_BIN")
    if env and Path(env).is_file():
        return env
    local = ANDROID_DIR / "gradlew"
    if local.is_file():
        return str(local)
    matcher = Path.home() / ".gradle" / "wrapper" / "dists"
    if matcher.is_dir():
        for p in sorted(matcher.glob("gradle-*/**/bin/gradle"), key=lambda x: x.stat().st_mtime, reverse=True):
            if p.is_file():
                return str(p)
    raise SystemExit("✘ 找不到 gradle（设置 GRADLE_BIN 或使用 Android Studio 生成 gradlew）")


def make_icon(source: Path | None, size: int) -> Image.Image:
    if source is not None:
        img = Image.open(source).convert("RGBA")
        w, h = img.size
        side = min(w, h)
        left = (w - side) // 2
        top = (h - side) // 2
        img = img.crop((left, top, left + side, top + side)).resize((size, size), Image.Resampling.LANCZOS)
        return img
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    r = int(size * 0.22)
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=r, fill=(17, 24, 39, 255))
    pad = int(size * 0.26)
    d.ellipse([pad, pad, size - pad, size - pad], outline=(77, 141, 255, 255), width=max(2, size // 18))
    c = int(size * 0.12)
    m = size // 2
    d.rounded_rectangle([m - c, m - c, m + c, m + c], radius=max(2, size // 30), fill=(77, 141, 255, 255))
    return im


def main() -> int:
    ap = argparse.ArgumentParser(description="构建自定义名称/包名/图标的 Android Agent 变体 APK")
    ap.add_argument("--name", required=True, help="桌面应用显示名称（app_name）")
    ap.add_argument("--app-id", required=True, help="自定义 applicationId，如 com.example.studio.agent")
    ap.add_argument("--icon", default=None, help="图标 PNG/JPG 路径（不传则用内置默认图标）")
    ap.add_argument("--version-name", default="0.1.0")
    ap.add_argument("--version-code", type=int, default=1)
    ap.add_argument("--ws-url", default=None, help="覆盖 Agent WS 地址（默认 ws://127.0.0.1:8840/agent/v2/ws）")
    ap.add_argument("--token", default=os.environ.get("PHONECTL_TOKEN", ""), help="写入 APK 的 token（debug 临时方案）")
    ap.add_argument("--script-key", default=os.environ.get("PHONECTL_SCRIPT_KEY", ""), help="写入 APK 的脚本解密密钥（AES-GCM，对应控制面 PHONECTL_SCRIPT_KEY）")
    ap.add_argument("--out", default=str(ROOT / "dist"), help="产物输出目录")
    ap.add_argument("--release", action="store_true", help="构建 release 并正式签名（未指定 keystore 时自动生成）")
    ap.add_argument("--keystore", default=None, help="JKS keystore 路径（release；不传自动生成到 packaging/android/keystores/）")
    ap.add_argument("--ks-pass", default=None, help="keystore 密码（默认自动生成随机密码并保存到同目录 .pass 文件）")
    ap.add_argument("--key-alias", default="phonectl", help="签名 key alias")
    ap.add_argument("--key-pass", default=None, help="key 密码（默认同 keystore 密码）")
    ap.add_argument("--skip-tests", action="store_true", help="跳过 JVM 单测（默认运行）")
    args = ap.parse_args()

    if not APP_ID_RE.match(args.app_id):
        raise SystemExit(f"✘ 非法 app-id: {args.app_id}")
    if not args.name.strip():
        raise SystemExit("✘ 应用名不能为空")
    icon_path = Path(args.icon).expanduser().resolve() if args.icon else None
    if icon_path is not None and not icon_path.is_file():
        raise SystemExit(f"✘ 图标文件不存在: {icon_path}")
    gradle = find_gradle()

    # 备份默认图标，构建结束恢复
    backups: dict[Path, bytes] = {}
    for dpi, _ in ICON_SIZES:
        p = RES_DIR / f"mipmap-{dpi}" / "ic_launcher.png"
        if p.is_file():
            backups[p] = p.read_bytes()
    try:
        for dpi, size in ICON_SIZES:
            p = RES_DIR / f"mipmap-{dpi}" / "ic_launcher.png"
            p.parent.mkdir(parents=True, exist_ok=True)
            make_icon(icon_path, size).save(p)

        cmd = [gradle, "--no-daemon", "-q"]
        if not args.skip_tests:
            cmd.append("testDebugUnitTest")
        cs = "assembleRelease" if args.release else "assembleDebug"
        cmd += [
            cs,
            f"-PphonectlAppName={args.name}",
            f"-PphonectlAppId={args.app_id}",
            f"-PphonectlVersionName={args.version_name}",
            f"-PphonectlVersionCode={args.version_code}",
            f"-PphonectlToken={args.token}",
            f"-PphonectlScriptKey={args.script_key}",
        ]
        if args.ws_url:
            cmd.append(f"-PphonectlWsUrl={args.ws_url}")
        ks_info = None
        if args.release:
            ks_path = Path(args.keystore).expanduser().resolve() if args.keystore else (
                ROOT / "packaging" / "android" / "keystores" / f"{args.app_id}.jks")
            if not ks_path.exists():
                ks_path.parent.mkdir(parents=True, exist_ok=True)
                ks_pass = args.ks_pass or __import__("secrets").token_urlsafe(18)
                key_pass = args.key_pass or ks_pass
                keytool = os.environ.get("KEYTOOL") or "keytool"
                kt = subprocess.run([
                    keytool, "-genkeypair", "-v", "-keystore", str(ks_path),
                    "-storepass", ks_pass, "-keypass", key_pass,
                    "-alias", args.key_alias, "-keyalg", "RSA", "-keysize", "2048",
                    "-validity", "10000", "-dname", "CN=phone-ctl, OU=Agent, O=phone-ctl, C=CN",
                ], capture_output=True, text=True)
                if kt.returncode != 0:
                    print(f"✘ keytool 生成 keystore 失败: {kt.stderr[-400:]}", file=sys.stderr)
                    return 1
                (ks_path.with_suffix(".pass")).write_text(
                    f"store={ks_pass}\nkey={key_pass}\nalias={args.key_alias}\n", encoding="utf-8")
                os.chmod(ks_path.with_suffix(".pass"), 0o600)
                print(f"✔ 已生成签名 keystore: {ks_path}（密码存 {ks_path.with_suffix('.pass')}）")
            else:
                pass_file = ks_path.with_suffix(".pass")
                saved: dict[str, str] = {}
                if pass_file.is_file():
                    for line in pass_file.read_text(encoding="utf-8").splitlines():
                        if "=" in line:
                            k, v = line.split("=", 1)
                            saved[k.strip()] = v.strip()
                ks_pass = args.ks_pass or saved.get("store") or ""
                key_pass = args.key_pass or saved.get("key") or ks_pass
                if not ks_pass:
                    print(f"✘ 找不到 {ks_path.with_suffix('.pass')} 且未传 --ks-pass", file=sys.stderr)
                    return 1
            ks_info = ks_path
            cmd += [
                f"-PphonectlStoreFile={ks_path}",
                f"-PphonectlStorePassword={ks_pass}",
                f"-PphonectlKeyAlias={args.key_alias}",
                f"-PphonectlKeyPassword={key_pass}",
            ]
        print("▶", " ".join(cmd[:4]), "...")
        r = subprocess.run(cmd, cwd=str(ANDROID_DIR))
        if r.returncode != 0:
            print(f"✘ Gradle 构建失败（exit {r.returncode}）", file=sys.stderr)
            return r.returncode
        apk = APP_DIR / "build" / "outputs" / "apk" / ("release/app-release.apk" if args.release else "debug/app-debug.apk")
        if not apk.is_file():
            print("✘ 未找到 APK 输出", file=sys.stderr)
            return 1
        out_dir = Path(args.out).expanduser().resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        variant_tag = "release" if args.release else "debug"
        out_apk = out_dir / f"{args.app_id}-{args.version_name}-{variant_tag}.apk"
        shutil.copy2(apk, out_apk)
        if args.release and ks_info is not None:
            # 优先用 apksigner 校验签名并打印证书指纹
            apksigner = os.environ.get("APKSIGNER")
            if not apksigner:
                sdk = Path.home() / "Library" / "Android" / "sdk" / "build-tools"
                candidates = sorted(sdk.glob("*/apksigner"), reverse=True) if sdk.is_dir() else []
                apksigner = str(candidates[0]) if candidates else "apksigner"
            vr = subprocess.run([apksigner, "verify", "--print-certs", str(out_apk)],
                                capture_output=True, text=True)
            if vr.returncode != 0:
                print(f"✘ apksigner 校验失败: {vr.stderr[-300:]}", file=sys.stderr)
                return 1
            cert = [ln.strip() for ln in vr.stdout.splitlines() if "SHA-256 digest" in ln]
            print(f"✔ 签名校验通过: {cert[0] if cert else 'apksigner verify ok'}")
        print(f"✔ 变体 APK: {out_apk}")
        print(f"  name={args.name!r}  package={args.app_id}  version={args.version_name}({args.version_code})  "
              f"icon={'custom' if icon_path else 'default'}  build={variant_tag}")
        return 0
    finally:
        for p, data in backups.items():
            try:
                p.write_bytes(data)
            except Exception:  # noqa: BLE001
                pass


if __name__ == "__main__":
    raise SystemExit(main())
