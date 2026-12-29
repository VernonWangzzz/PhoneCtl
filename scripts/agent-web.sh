#!/usr/bin/env bash
# phone-ctl Agent 会话页启动器：DeepSeek Harness Web（stock 包）+ phone-ctl MCP。
# 用法： scripts/agent-web.sh [--port N]
# 环境变量：
#   PHONECTL_TOKEN             phone-ctl MCP 令牌（与 phonectl mcp / serve 一致；为空则不鉴权）
#   PHONECTL_MCP_URL           默认 http://127.0.0.1:8841/mcp
#   PHONECTL_AGENT_PORT        默认 8830
#   PHONECTL_DATA              phone-ctl 数据根（默认 ~/Library/Application Support/phone-ctl）
#   PHONECTL_DSH_HOME          默认 $PHONECTL_DATA/chat/dsh-home
#   PHONECTL_AGENT_WORKSPACE_ROOT  默认 $PHONECTL_DATA/chat/workspace-root
#   PHONECTL_AGENT_SKILLS_DIR  默认 <repo>/profiles/skills
#   PHONECTL_DSH_VERSION       默认 0.4.0-alpha.1（用 `npx -y @deepseek-ai/dsh@版本`）
#   PHONECTL_DSH_BIN           指定 dsh 可执行文件（覆盖 npx）；PHONECTL_DSH_USE_PATH=1 用 PATH 里的 dsh
#   PHONECTL_AGENT_PUBLIC_URL  对外公告地址（经反代时，如 https://agent.example.com/）
#   PHONECTL_AGENT_TRUSTED_HOSTS 反代域名列表（空格分隔，逐个转 --trusted-host）
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${PHONECTL_AGENT_PORT:-8830}"
MCP_URL="${PHONECTL_MCP_URL:-http://127.0.0.1:8841/mcp}"
TOKEN="${PHONECTL_TOKEN:-}"
DATA_ROOT="${PHONECTL_DATA:-$HOME/Library/Application Support/phone-ctl}"
CHAT_DIR="$DATA_ROOT/chat"
DSH_HOME="${PHONECTL_DSH_HOME:-$CHAT_DIR/dsh-home}"
WORKSPACE_ROOT="${PHONECTL_AGENT_WORKSPACE_ROOT:-$CHAT_DIR/workspace-root}"
SKILLS_DIR="${PHONECTL_AGENT_SKILLS_DIR:-$ROOT/profiles/skills}"
DSH_VERSION="${PHONECTL_DSH_VERSION:-0.4.0-alpha.1}"
TPL="$ROOT/profiles/agent-web/phone-ctl.patch.yml.tpl"
PATCH_OUT="$CHAT_DIR/phone-ctl.patch.yml"

mkdir -p "$DSH_HOME" "$WORKSPACE_ROOT" "$CHAT_DIR"
chmod 700 "$CHAT_DIR" 2>/dev/null || true

# 找满足 dsh 要求的 Node（^24.22.3 或 >=26.13.1）：当前 node 不满足时尝试 nvm
node_ok() {
  node -e 'const [a,b,c]=process.versions.node.split(".").map(Number); const ok=(a===24 && (b>22 || (b===22 && c>=3))) || (a===26 && (b>13 || (b===13 && c>=1))) || a>26; process.exit(ok?0:1);' 2>/dev/null
}
if ! command -v node >/dev/null 2>&1 || ! node_ok; then
  if [ -s "${NVM_DIR:-$HOME/.nvm}/nvm.sh" ]; then
    # shellcheck disable=SC1090
    . "${NVM_DIR:-$HOME/.nvm}/nvm.sh" >/dev/null 2>&1 || true
    nvm use 24.22.3 >/dev/null 2>&1 || nvm install 24.22.3 >/dev/null 2>&1 || true
  fi
fi
if ! node_ok; then
  echo "✘ 需要 Node ^24.22.3 或 >=26.13.1（当前: $(node -v 2>/dev/null || echo none)）；请安装 Node 24.22.3+ 后重试" >&2
  exit 1
fi

# 渲染 patch（0600，不让 token 落日志）
PHONECTL_TOKEN="$TOKEN" MCP_URL="$MCP_URL" WORKSPACE_ROOT="$WORKSPACE_ROOT" SKILLS_DIR="$SKILLS_DIR" \
python3 - "$TPL" "$PATCH_OUT" <<'PY'
import os, sys
tpl, out = sys.argv[1], sys.argv[2]
text = open(tpl, encoding="utf-8").read()
for key, ph in [("PHONECTL_TOKEN", "__PHONECTL_TOKEN__"), ("MCP_URL", "__MCP_URL__"),
                ("WORKSPACE_ROOT", "__WORKSPACE_ROOT__"), ("SKILLS_DIR", "__SKILLS_DIR__")]:
    text = text.replace(ph, os.environ.get(key, ""))
open(out, "w", encoding="utf-8").write(text)
os.chmod(out, 0o600)
PY

export DSH_HOME
export DSH_TELEMETRY_DISABLED=1  # 兜底：任何值都禁用 OTel 会话日志上传
if [ -n "${DEEPSEEK_BASE_URL:-}" ] && [[ "$DEEPSEEK_BASE_URL" != */anthropic* ]]; then
  echo "⚠ 检测到 DEEPSEEK_BASE_URL=${DEEPSEEK_BASE_URL}；DSH 使用 Messages 协议，需要 .../anthropic 结尾（官方默认留空即可）" >&2
fi

CMD=(npx -y "@deepseek-ai/dsh@${DSH_VERSION}")
if [ -n "${PHONECTL_DSH_BIN:-}" ]; then
  CMD=("$PHONECTL_DSH_BIN")
elif [ "${PHONECTL_DSH_USE_PATH:-0}" = "1" ]; then
  CMD=(dsh)
elif [ "${PHONECTL_DSH_FORK:-1}" != "0" ] && [ -f "$ROOT/third_party/dsh/packages/client/ui-phone-ctl/lib/client.js" ]; then
  # 已构建 fork（含 ui-phone-ctl 客户端插件）：用 fork 的 dsh，并挂上插件
  printf '\n# phone-ctl 客户端插件（fork 构建）\n- insert:\n    - id: ui-phone-ctl\n      name: '"'"'@deepseek-ai/dsh-client-ui-phone-ctl'"'"'\n' >> "$PATCH_OUT"
  CMD=(pnpm --dir "$ROOT/third_party/dsh" dsh)
fi
EXTRA=()
if [ -n "${PHONECTL_AGENT_PUBLIC_URL:-}" ]; then
  EXTRA+=(--public-url "$PHONECTL_AGENT_PUBLIC_URL")
fi
for h in ${PHONECTL_AGENT_TRUSTED_HOSTS:-}; do
  EXTRA+=(--trusted-host "$h")
done
echo "phone-ctl agent-web → http://127.0.0.1:${PORT}/"
echo "  MCP: $MCP_URL · DSH_HOME: $DSH_HOME · workspace-root: $WORKSPACE_ROOT"

# 运行 dsh 并把入口 URL（带一次性 token）写入 $CHAT_DIR/agent-url.txt，
# 供控制面 GET /agent/entry 302 跳转（设备墙顶栏「Agent 会话 ↗」按钮）。
LOG="$CHAT_DIR/agent-web.log"
URL_FILE="$CHAT_DIR/agent-url.txt"
rm -f "$URL_FILE"
"${CMD[@]}" --profile web --patch "$PATCH_OUT" --no-open --port "$PORT" ${EXTRA[@]+"${EXTRA[@]}"} "$@" 2>&1 \
  | tee "$LOG" \
  | while IFS= read -r line; do
      printf '%s\n' "$line"
      case "$line" in
        *"dsh web: "*)
          url="${line#*dsh web: }"
          url="${url%%[[:space:]]*}"
          printf '%s' "$url" > "$URL_FILE"
          chmod 600 "$URL_FILE" 2>/dev/null || true
          ;;
      esac
    done
