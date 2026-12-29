#!/usr/bin/env bash
# phone-ctl 一键发布：门禁 → 打三件套（macOS .app/.dmg、Android release APK、文档站）→ release manifest → git tag。
#
# 用法（cwd 任意，脚本自己切到仓库根）：
#   bash scripts/release.sh                                   # 门禁 + macOS dmg（独立运行时）+ 文档站 + manifest + 本地 tag
#   bash scripts/release.sh --apk --ws-url ws://10.0.0.5:8840/agent/v2/ws   # 再加 Android release APK
#   bash scripts/release.sh --dry-run                         # 只打印将要执行的命令，不构建、不写文件、不打 tag
#   bash scripts/release.sh --no-gate --no-tag --out dist/releases/v0.1.0   # 跳过门禁/不打 tag，指定输出目录
#
# 产物目录（默认 dist/releases/v<版本>/）：
#   PhoneCtl-<版本>.dmg          macOS 安装包（独立运行时；ad-hoc 签名，未公证）
#   <app-id>-<版本>-release.apk  Android Agent（正式签名；需 --apk --ws-url）
#   docs-site/                   静态文档站（用户手册，可直接丢静态托管）
#   release-manifest.json        phonectl upgrade --check 读的离线 manifest（latest/downloads/notes）
#   SHA256SUMS                   所有产物的 sha256
#
# 约定（与仓库既有习惯一致）：
#   - 版本号默认取 pyproject.toml；--version 只影响安装包/manifest/tag，不会改源码里的版本号（会警告）。
#   - 默认**不 push**；要推送提交与 tag 显式加 --push。
#   - git 工作区不干净时不打 tag（只提示），避免把脏树当发布点。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [ -x .venv/bin/python ]; then
  PY=".venv/bin/python"
else
  PY="${PYTHON:-python3}"
fi

usage() {
  cat <<'USAGE'
用法: bash scripts/release.sh [选项]

通用
  --version X.Y.Z        发布版本号（默认读 pyproject.toml 的 version）
  --out DIR              输出目录（默认 dist/releases/v<版本>）
  --dry-run              只打印计划，不执行构建/写文件/打 tag
  --no-gate              跳过 scripts/ci.sh 门禁（compileall + pytest + Android 单测）
  --no-tag               不创建 git tag
  --push                 构建成功后 push 当前分支与 tag（默认不 push）
  --notes TEXT           写进 release-manifest.json 的 notes（发布说明）
  --client               强客户端预设：独立运行时 + 自动校验/获取内置二进制 + 构建后跑 client-smoke
  --client-smoke         构建完 dmg 后跑 tools/client-smoke.py（挂载 dmg + cwd=/ + PATH 剥空起 serve 验端点）
  --native               桌面包用「原生启动器 + 浏览器」（旧壳；默认是 Electron 窗口壳）
  --electron-smoke       构建完 dmg 后再跑 tools/electron-smoke.py（Electron 壳结构 + 真启动验收）
  --url-base URL         manifest 里下载地址前缀（默认 file:// 绝对路径，便于本机自测）
  --no-docs              不构建 docs-site
  --win-zip PATH         把已在 Windows 上构建好的 PhoneCtl-<ver>-win-x64.zip 纳入本次发布（拷贝进输出目录并写进 manifest win32-amd64）

macOS 桌面包（默认开；非 macOS 自动跳过）
  --no-dmg               不构建 .app/.dmg
  --shell                用「壳版」启动器（依赖仓库 .venv），默认是独立运行时 --standalone
  （桌面包默认：Electron 窗口壳 — packaging/desktop/build_electron.py；--native 切回原生启动器+浏览器）
  --runtime-dir DIR      复用已构建的 PyInstaller onedir（省几分钟；注意里面是当时的代码）
  --sign-identity ID     codesign 身份；默认 "-"（ad-hoc）；传 "" 或 --no-sign 跳过签名
  --no-sign              不签名
  --notarize             对 DMG 走 notarytool + stapler（需 --keychain-profile 或 --apple-id/--team-id）
  --keychain-profile P   notarytool keychain profile（推荐）
  --apple-id A --team-id T
  --keep-app             保留构建中间产物 PhoneCtl.app（默认 dmg 成功后删掉，省 135MB）

Android Agent APK（默认关）
  --apk                  构建 release 签名 APK
  --ws-url URL           Agent 连接控制面的 WS 地址（--apk 时必填；手机上的 127.0.0.1 是手机自己）
  --app-id ID            包名（默认 io.phonectl.agent）
  --app-name NAME        应用显示名（默认 "phone-ctl Agent"）
  --icon PATH            图标 PNG/JPG（默认内置图标）
  --version-code N       versionCode（默认由版本号算：major*10000+minor*100+patch）
  --apk-token TOKEN      写入 APK 的 token（内测用；正式分发请改用租户 key/自行填写）
  --script-key KEY       写入 APK 的脚本解密密文密钥（对应控制面 PHONECTL_SCRIPT_KEY）
  --keystore PATH / --ks-pass PASS   指定 JKS 与密码（默认 packaging/android/keystores/ 自动生成/复用）
  --skip-apk-tests       跳过 Android JVM 单测（门禁已跑过时用）

  -h, --help             显示本帮助
USAGE
}

VERSION=""
OUT=""
DRY=0
GATE=1
TAG=1
PUSH=0
NOTES=""
URL_BASE=""
DOCS=1

DMG=1
WIN_ZIP=""
CLIENT=0
CLIENT_SMOKE=0
ELECTRON_SHELL=1
ELECTRON_SMOKE=0
STANDALONE=1
RUNTIME_DIR=""
SIGN_IDENTITY="-"
NOTARIZE=0
KEYCHAIN_PROFILE=""
APPLE_ID=""
TEAM_ID=""
KEEP_APP=0

APK=0
WS_URL=""
APP_ID="io.phonectl.agent"
APP_NAME="phone-ctl Agent"
ICON=""
VERSION_CODE=""
APK_TOKEN=""
SCRIPT_KEY=""
KEYSTORE=""
KS_PASS=""
SKIP_APK_TESTS=0

while [ $# -gt 0 ]; do
  case "$1" in
    --version) VERSION="${2:-}"; shift 2 ;;
    --out) OUT="${2:-}"; shift 2 ;;
    --dry-run) DRY=1; shift ;;
    --no-gate) GATE=0; shift ;;
    --no-tag) TAG=0; shift ;;
    --push) PUSH=1; shift ;;
    --notes) NOTES="${2:-}"; shift 2 ;;
    --url-base) URL_BASE="${2:-}"; shift 2 ;;
    --no-docs) DOCS=0; shift ;;
    --win-zip) WIN_ZIP="${2:-}"; shift 2 ;;
    --no-dmg) DMG=0; shift ;;
    --client) CLIENT=1; shift ;;
    --client-smoke) CLIENT_SMOKE=1; shift ;;
    --native) ELECTRON_SHELL=0; shift ;;
    --electron-smoke) ELECTRON_SMOKE=1; shift ;;
    --shell) STANDALONE=0; shift ;;
    --runtime-dir) RUNTIME_DIR="${2:-}"; shift 2 ;;
    --sign-identity) SIGN_IDENTITY="${2:-}"; shift 2 ;;
    --no-sign) SIGN_IDENTITY=""; shift ;;
    --notarize) NOTARIZE=1; shift ;;
    --keychain-profile) KEYCHAIN_PROFILE="${2:-}"; shift 2 ;;
    --apple-id) APPLE_ID="${2:-}"; shift 2 ;;
    --team-id) TEAM_ID="${2:-}"; shift 2 ;;
    --keep-app) KEEP_APP=1; shift ;;
    --apk) APK=1; shift ;;
    --ws-url) WS_URL="${2:-}"; shift 2 ;;
    --app-id) APP_ID="${2:-}"; shift 2 ;;
    --app-name) APP_NAME="${2:-}"; shift 2 ;;
    --icon) ICON="${2:-}"; shift 2 ;;
    --version-code) VERSION_CODE="${2:-}"; shift 2 ;;
    --apk-token) APK_TOKEN="${2:-}"; shift 2 ;;
    --script-key) SCRIPT_KEY="${2:-}"; shift 2 ;;
    --keystore) KEYSTORE="${2:-}"; shift 2 ;;
    --ks-pass) KS_PASS="${2:-}"; shift 2 ;;
    --skip-apk-tests) SKIP_APK_TESTS=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "✘ 未知参数: $1（--help 看用法）" >&2; exit 2 ;;
  esac
done

PYPROJECT_VERSION="$(grep -E '^version[[:space:]]*=' pyproject.toml | head -1 | sed -E 's/.*"([^"]+)".*/\1/')"
if [ -z "$VERSION" ]; then
  VERSION="$PYPROJECT_VERSION"
fi
if ! printf '%s' "$VERSION" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$'; then
  echo "✘ 版本号必须是 X.Y.Z（收到: ${VERSION}）" >&2
  exit 2
fi
if [ "$VERSION" != "$PYPROJECT_VERSION" ]; then
  echo "⚠ --version ${VERSION} 与 pyproject.toml 的 ${PYPROJECT_VERSION} 不一致：安装包/manifest/tag 用 ${VERSION}，"
  echo "  但 phonectl.__version__ 仍是 ${PYPROJECT_VERSION}（upgrade --check 比较的就是它）。发正式版前请同步改 pyproject.toml。"
fi

if [ -z "$OUT" ]; then
  OUT="dist/releases/v${VERSION}"
fi

if [ "$APK" = "1" ]; then
  if [ -z "$WS_URL" ]; then
    echo "✘ --apk 必须同时给 --ws-url（默认 ws://127.0.0.1:8840 在手机上连的是手机自己）" >&2
    exit 2
  fi
  if [ -z "$VERSION_CODE" ]; then
    V_MAJ="$(echo "$VERSION" | cut -d. -f1)"
    V_MIN="$(echo "$VERSION" | cut -d. -f2)"
    V_PAT="$(echo "$VERSION" | cut -d. -f3)"
    VERSION_CODE=$(( V_MAJ * 10000 + V_MIN * 100 + V_PAT ))
  fi
fi

if [ "$NOTARIZE" = "1" ] && [ -z "$KEYCHAIN_PROFILE" ] && { [ -z "$APPLE_ID" ] || [ -z "$TEAM_ID" ]; }; then
  echo "✘ --notarize 需要 --keychain-profile 或同时给 --apple-id 与 --team-id" >&2
  exit 2
fi

if [ "$CLIENT" = "1" ]; then
  STANDALONE=1
  CLIENT_SMOKE=1
  ELECTRON_SMOKE=1
  RUNTIME_DIR=""   # 强客户端不复用旧运行时（里面是当时的代码）
fi

if [ "$ELECTRON_SHELL" = "1" ] && [ "$STANDALONE" = "0" ]; then
  echo "✘ --shell 与 Electron 壳互斥（Electron 壳自带独立运行时；要旧壳版请加 --native）" >&2
  exit 2
fi
if [ "$ELECTRON_SHELL" = "1" ] && [ "$NOTARIZE" = "1" ]; then
  echo "✘ Electron 壳的公证需要 hardenedRuntime + entitlements，尚未验证；请去掉 --notarize 或加 --native" >&2
  exit 2
fi

OS_NAME="$(uname -s)"
if [ "$DMG" = "1" ] && [ "$OS_NAME" != "Darwin" ]; then
  echo "… 非 macOS（${OS_NAME}），跳过桌面 .app/.dmg"
  DMG=0
fi

run() {
  if [ "$DRY" = "1" ]; then
    echo "  [dry-run] $*"
  else
    echo "  \$ $*"
    "$@"
  fi
}

echo "== phone-ctl release v${VERSION}"
echo "   输出目录: $OUT"
echo "   门禁: $([ "$GATE" = 1 ] && echo 'scripts/ci.sh' || echo '跳过')  桌面包: $([ "$DMG" = 1 ] && echo '构建' || echo '跳过')  APK: $([ "$APK" = 1 ] && echo '构建' || echo '跳过')  WinZip: $([ -n "$WIN_ZIP" ] && echo '纳入' || echo '不含')  文档站: $([ "$DOCS" = 1 ] && echo '构建' || echo '跳过')  client-smoke: $([ "$CLIENT_SMOKE" = 1 ] && echo '跑' || echo '不跑')  tag: $([ "$TAG" = 1 ] && echo "v${VERSION}" || echo '不打')"

# ---------------------------------------------------------------- 1/5 门禁
echo "== [1/5] 门禁"
if [ "$GATE" = "1" ]; then
  run bash scripts/ci.sh
else
  echo "  已跳过（--no-gate）"
fi

if [ "$DRY" != "1" ]; then
  mkdir -p "$OUT"
fi

# ---------------------------------------------------------------- 2/5 macOS 桌面包
STAGE="${OUT}/_stage"
echo "== [2/5] macOS 桌面包"
if [ "$DMG" = "1" ]; then
  if [ "$STANDALONE" = "1" ] && [ -z "$RUNTIME_DIR" ]; then
    echo "  … 校验/获取内置二进制（adb / ffmpeg；按 packaging/desktop/bins.lock.json 校验 sha256）"
    run python3 packaging/desktop/fetch_bins.py --verify || echo "  （缺件 → 用下面的 --fetch 补齐）"
    run python3 packaging/desktop/fetch_bins.py --fetch
    if [ "$DRY" != "1" ]; then
      echo "    内置：web 资源 + runtime/js + scrcpy-server + adb + ffmpeg(LGPL) + licenses（Resources/licenses/）"
    fi
  fi
  if [ "$ELECTRON_SHELL" = "1" ]; then
    electron_args=(packaging/desktop/build_electron.py --out "$STAGE" --version "$VERSION")
    if [ -n "$RUNTIME_DIR" ]; then
      electron_args+=(--runtime-dir "$RUNTIME_DIR")
    fi
    if [ -n "$SIGN_IDENTITY" ]; then
      electron_args+=(--sign-identity "$SIGN_IDENTITY")
    fi
    run "$PY" "${electron_args[@]}"
  else
  desktop_args=(packaging/desktop/build_app.py --out "$STAGE" --dmg --version "$VERSION")
  if [ -n "$RUNTIME_DIR" ]; then
    echo "  ⚠ 复用已有运行时目录: ${RUNTIME_DIR}（打包进去的是当时那份代码，确认是本次要发的版本）"
    desktop_args+=(--runtime-dir "$RUNTIME_DIR")
  elif [ "$STANDALONE" = "1" ]; then
    desktop_args+=(--standalone)
  else
    echo "  ⚠ 壳版启动器：装到用户机器上需要仓库与 .venv，仅适合内测"
  fi
  if [ -n "$SIGN_IDENTITY" ]; then
    desktop_args+=(--sign-identity "$SIGN_IDENTITY")
  fi
  if [ "$NOTARIZE" = "1" ]; then
    desktop_args+=(--notarize)
    if [ -n "$KEYCHAIN_PROFILE" ]; then
      desktop_args+=(--keychain-profile "$KEYCHAIN_PROFILE")
    else
      desktop_args+=(--apple-id "$APPLE_ID" --team-id "$TEAM_ID")
    fi
  fi
  run "$PY" "${desktop_args[@]}"
  fi
  if [ "$DRY" != "1" ]; then
    dmg_src="${STAGE}/PhoneCtl-${VERSION}.dmg"
    if [ ! -f "$dmg_src" ]; then
      echo "✘ 没找到 DMG 产物: $dmg_src" >&2
      exit 1
    fi
    mv -f "$dmg_src" "${OUT}/PhoneCtl-${VERSION}.dmg"
    echo "  ✔ ${OUT}/PhoneCtl-${VERSION}.dmg"
    if [ "$CLIENT_SMOKE" = "1" ]; then
      echo "  … client-smoke：挂载 dmg + cwd=/ + 干净数据目录 + PATH 剥空起 serve 验端点"
      if [ "$DRY" = "1" ]; then
        run "$PY" tools/client-smoke.py --dmg "${OUT}/PhoneCtl-${VERSION}.dmg" --json
      else
        smoke_json="${OUT}/.client-smoke.json"
        if ! "$PY" tools/client-smoke.py --dmg "${OUT}/PhoneCtl-${VERSION}.dmg" --json > "$smoke_json"; then
          cat "$smoke_json" || true
          rm -f "$smoke_json"
          echo "✘ client-smoke 失败" >&2
          exit 1
        fi
        cat "$smoke_json"; echo
        if ! "$PY" -c 'import json,sys
d=json.load(open(sys.argv[1]))
flags={"web 资源已内置": all(d.get(k)==200 for k in ("index","js","css","rev")),
       "scrcpy 已内置": bool(d.get("scrcpy_bundled")),
       "adb 已内置": bool(d.get("adb_bundled")),
       "ffmpeg(LGPL) 已内置": bool(d.get("ffmpeg_bundled")),
       "client-smoke ok": bool(d.get("ok"))}
print("  " + " / ".join(("✔ " if v else "✘ ") + k for k,v in flags.items()))
sys.exit(0 if all(flags.values()) else 1)' "$smoke_json"; then
          rm -f "$smoke_json"
          echo "✘ client-smoke 汇总检查未通过" >&2
          exit 1
        fi
        rm -f "$smoke_json"
      fi
    fi
    if [ "$ELECTRON_SMOKE" = "1" ] && [ "$ELECTRON_SHELL" = "1" ]; then
      echo "  … electron-smoke：Electron 壳结构 + 边车自检 + 隐藏窗口真启动（验 /health、/devices、/client/status 与退出清理）"
      if [ "$DRY" = "1" ]; then
        run "$PY" tools/electron-smoke.py --dmg "${OUT}/PhoneCtl-${VERSION}.dmg" --json
      else
        "$PY" tools/electron-smoke.py --dmg "${OUT}/PhoneCtl-${VERSION}.dmg" --json
      fi
    fi
    if [ "$KEEP_APP" != "1" ] && [ -d "${STAGE}/PhoneCtl.app" ]; then
      rm -rf "${STAGE}/PhoneCtl.app"
      echo "  （已删掉中间产物 PhoneCtl.app；要保留加 --keep-app）"
    fi
    if [ "$KEEP_APP" != "1" ] && [ -d "${STAGE}/_electron_stage" ]; then
      rm -rf "${STAGE}/_electron_stage"
      echo "  （已删掉 Electron 打包中间目录 _electron_stage；要保留加 --keep-app）"
    fi
  fi
else
  if [ "$CLIENT_SMOKE" = "1" ]; then
    echo "  已跳过（--no-dmg：没有 dmg 可跑 client-smoke）"
  else
    echo "  已跳过"
  fi
fi

# ---------------------------------------------------------------- 3/5 Android APK
echo "== [3/5] Android Agent APK"
if [ "$APK" = "1" ]; then
  variant_args=(packaging/android/make_variant.py --name "$APP_NAME" --app-id "$APP_ID"
                --version-name "$VERSION" --version-code "$VERSION_CODE" --release
                --ws-url "$WS_URL" --out "$STAGE")
  [ -n "$ICON" ] && variant_args+=(--icon "$ICON")
  [ -n "$APK_TOKEN" ] && variant_args+=(--token "$APK_TOKEN")
  [ -n "$SCRIPT_KEY" ] && variant_args+=(--script-key "$SCRIPT_KEY")
  [ -n "$KEYSTORE" ] && variant_args+=(--keystore "$KEYSTORE")
  [ -n "$KS_PASS" ] && variant_args+=(--ks-pass "$KS_PASS")
  [ "$SKIP_APK_TESTS" = "1" ] && variant_args+=(--skip-tests)
  run python3 "${variant_args[@]}"
  if [ "$DRY" != "1" ]; then
    apk_src="${STAGE}/${APP_ID}-${VERSION}-release.apk"
    if [ ! -f "$apk_src" ]; then
      echo "✘ 没找到 APK 产物: $apk_src" >&2
      exit 1
    fi
    mv -f "$apk_src" "${OUT}/${APP_ID}-${VERSION}-release.apk"
    echo "  ✔ ${OUT}/${APP_ID}-${VERSION}-release.apk"
    echo "  … 别忘了：APK 里的 ws-url 是 ${WS_URL}；keystore 在 packaging/android/keystores/，请自行备份（丢了不能升级同包名）"
  fi
else
  echo "  已跳过（要发安卓端加 --apk --ws-url ...）"
fi

# ---------------------------------------------------------------- 4/5 文档站
echo "== [4/5] 文档站"
if [ "$DOCS" = "1" ]; then
  run "$PY" tools/docs-site/build.py --out "${STAGE}/docs-site"
  if [ "$DRY" != "1" ]; then
    rm -rf "${OUT}/docs-site"
    mv "${STAGE}/docs-site" "${OUT}/docs-site"
    echo "  ✔ ${OUT}/docs-site（index.html 可直接托管）"
  fi
else
  echo "  已跳过"
fi

# ---------------------------------------------------------------- 4.5/5 Windows 绿色 zip（外部 Windows 机器构建后传入）
if [ -n "$WIN_ZIP" ]; then
  echo "== [4.5/5] Windows 绿色 zip"
  if [ ! -f "$WIN_ZIP" ]; then
    echo "✘ --win-zip 文件不存在: $WIN_ZIP" >&2
    exit 2
  fi
  win_base="$(basename "$WIN_ZIP")"
  case "$win_base" in
    *-win-*.zip) ;;
    *) echo "⚠ --win-zip 文件名不含 -win-（manifest 会按文件名映射平台键，建议 PhoneCtl-<版本>-win-x64.zip）" ;;
  esac
  case "$win_base" in
    *"${VERSION}"*) ;;
    *) echo "⚠ --win-zip 文件名（${win_base}）不含版本号 ${VERSION}，确认是本次要发的包" ;;
  esac
  if [ "$DRY" = "1" ]; then
    echo "  [dry-run] 将拷贝 ${WIN_ZIP} → ${OUT}/${win_base} 并纳入 manifest（win32-amd64）"
  else
    mkdir -p "$OUT"
    cp -f "$WIN_ZIP" "${OUT}/${win_base}"
    echo "  ✔ ${OUT}/${win_base}（$(wc -c < "${OUT}/${win_base}" | tr -d ' ') bytes）"
  fi
fi

# ---------------------------------------------------------------- 5/5 manifest + 校验和 + tag
echo "== [5/5] release manifest / SHA256SUMS / git tag"
if [ "$DRY" = "1" ]; then
  echo "  [dry-run] 将写 ${OUT}/release-manifest.json、${OUT}/SHA256SUMS"
  [ "$TAG" = "1" ] && echo "  [dry-run] git tag -a v${VERSION} -m 'release v${VERSION}'"
else
  manifest_args=(tools/release_manifest.py --out "$OUT" --version "$VERSION")
  [ -n "$NOTES" ] && manifest_args+=(--notes "$NOTES")
  [ -n "$URL_BASE" ] && manifest_args+=(--url-base "$URL_BASE")
  "$PY" "${manifest_args[@]}"

  if [ -d "$STAGE" ]; then
    if [ "$KEEP_APP" = "1" ]; then
      echo "  … 按 --keep-app 保留构建中间产物: $STAGE"
    else
      rm -rf "$STAGE"   # 里面的 _runtime/onedir（~180MB）与 PhoneCtl.app 都已进 dmg，不留
    fi
  fi

  if [ "$TAG" = "1" ]; then
    if [ -n "$(git status --porcelain)" ]; then
      echo "  ⚠ 工作区不干净，跳过打 tag（提交后再打：git tag -a v${VERSION} -m 'release v${VERSION}'）"
    elif git rev-parse -q --verify "refs/tags/v${VERSION}" >/dev/null 2>&1; then
      echo "  … tag v${VERSION} 已存在，跳过"
    else
      git tag -a "v${VERSION}" -m "release v${VERSION}"
      echo "  ✔ 已创建本地 tag v${VERSION}（未 push；要推送加 --push 或手动 git push origin v${VERSION}）"
    fi
  else
    echo "  … 按 --no-tag 未打 tag"
  fi
fi

if [ "$PUSH" = "1" ]; then
  if [ "$DRY" = "1" ]; then
    echo "  [dry-run] git push origin HEAD"
    [ "$TAG" = "1" ] && echo "  [dry-run] git push origin v${VERSION}"
  else
    run git push origin HEAD
    if [ "$TAG" = "1" ] && git rev-parse -q --verify "refs/tags/v${VERSION}" >/dev/null 2>&1; then
      run git push origin "v${VERSION}"
    fi
  fi
fi

echo
echo "== 完成：v${VERSION} → ${OUT}"
if [ "$DRY" != "1" ]; then
  ls -lh "$OUT" 2>/dev/null | sed 's/^/   /'
fi
cat <<NEXT

下一步（按需）：
  # 自测升级检查（manifest 已是 file:// 绝对地址）
  $PY -m phonectl upgrade --check --manifest "${OUT}/release-manifest.json"
  # 对外发布：把产物传到静态托管/内网，然后按 docs/release.md 把 manifest 里的 url 改成公网前缀（或加 --url-base 重新生成）
  # 服务端私有化部署见 docs/deploy.md；发布清单见 docs/release.md
NEXT
