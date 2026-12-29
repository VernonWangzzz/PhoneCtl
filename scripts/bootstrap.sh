#!/usr/bin/env bash
# phone-ctl 新机器一键装：体检依赖 → 建 venv → 装依赖 → 跑测试 → 打印用法。
#   用法: bash scripts/bootstrap.sh --check   # 只体检，不动任何东西
#         bash scripts/bootstrap.sh           # 全自动安装
# 需要你自己准备（脚本无法代劳）：
#   · Xcode 完整版 + 已登录 Apple ID（WDA 首次签名）
#   · iPhone：USB 连接、解锁、开发者模式、信任本电脑
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PHONECTL_PYTHON:-/opt/homebrew/bin/python3.13}"
IPHONE_USE_DIR="${IPHONE_USE_DIR:-$HOME/iPhone-use}"
CHECK_ONLY=0
[ "${1:-}" = "--check" ] && CHECK_ONLY=1

ok() { printf '  ✔ %s\n' "$1"; }
bad() { printf '  ✘ %s\n' "$1"; }
note() { printf '    %s\n' "$1"; }

echo "== 1/4 依赖体检 =="
FAIL=0
if [ -x "$PY" ]; then ok "python: $($PY -V 2>&1) ($PY)"; else
  bad "缺 Python 3.11+（找 python3.13 或 export PHONECTL_PYTHON=...）"; FAIL=1; fi
if xcodebuild -version >/dev/null 2>&1; then ok "Xcode: $(xcodebuild -version | head -1)"; else
  bad "缺完整版 Xcode（WDA 签名要用）"; FAIL=1; fi
if command -v xcrun >/dev/null 2>&1; then ok "xcrun/devicectl 可用"; else bad "缺 Xcode 命令行工具"; FAIL=1; fi
if [ -d "$IPHONE_USE_DIR" ]; then ok "iPhone Use: $IPHONE_USE_DIR"; else
  bad "缺 iPhone Use（git clone https://github.com/zhongerxin/iPhone-use.git $IPHONE_USE_DIR）"; FAIL=1; fi
if security find-identity -v -p codesigning 2>/dev/null | grep -q "Apple Development"; then
  ok "签名身份：有 Apple Development 证书"
else
  note "钥匙串里没有 Apple Development（Xcode → Settings → Accounts 登录 Apple ID 后才有）"
fi
UDID="$(xcrun devicectl list devices 2>/dev/null | grep -i connected | head -1 || true)"
if [ -n "$UDID" ]; then ok "已连接真机：$(echo "$UDID" | awk '{print $1}')"; else
  note "没看到 connected 真机（不影响安装；插 USB、解锁、信任本电脑后再用 phonectl devices 检查）"; fi

if [ "$CHECK_ONLY" = "1" ]; then
  echo; echo "只体检，未做改动。结果：$([ "$FAIL" = 0 ] && echo 通过 || echo 有阻塞项)"; exit "$FAIL"
fi
[ "$FAIL" = "0" ] || { echo; echo "先解决标 ✘ 的项再跑一次。"; exit 1; }

echo "== 2/4 建 venv 并装依赖 =="
cd "$ROOT"
if [ ! -x ".venv/bin/python" ]; then
  "$PY" -m venv .venv || { echo "venv 创建失败"; exit 1; }
fi
.venv/bin/pip install -q -U pip
.venv/bin/pip install -q -e ".[dev]" || { echo "依赖安装失败"; exit 1; }
ok "依赖已装（.venv）"

echo "== 3/4 跑单元测试 =="
.venv/bin/python -m pytest -q || { echo "测试失败，先排查"; exit 1; }

echo "== 4/4 下一步 =="
cat <<EOF

完成。日常：
  cd $ROOT
  .venv/bin/python -m phonectl devices          # 列设备
  .venv/bin/python -m phonectl serve            # HTTP 控制面 http://127.0.0.1:8840/
  .venv/bin/python -m phonectl mcp              # MCP server http://127.0.0.1:8841/mcp
  bash scripts/release.sh --client             # 打 macOS 桌面客户端 .dmg（需先装 desktop extra）

WDA 首次签名（按 iPhone Use 的方式配置一次）：
  cd $IPHONE_USE_DIR && python3 scripts/iphone_use.py   # 或按 iPhone Use README 完成 setup
EOF
