#!/usr/bin/env bash
# phone-ctl 一键启动：控制面 serve(8840) + MCP(8841) + Agent 会话页(8830)。
# 用法: scripts/start-all.sh [--no-agent-web] [--with-vision]
#   --no-agent-web  只起 serve + MCP（不装 DSH 会话页）
#   --with-vision   额外起视觉服务 8850（需先 pip install -r services/vision/requirements.txt）
# 幂等：端口已在监听的服务跳过；进程 PID 记在 $DATA_ROOT/logs/pids，日志在 $DATA_ROOT/logs/。
# 令牌：读/写 $DATA_ROOT/token（0600），serve 启动时自动 ensure_token；MCP 与会话页用同一个 token。
# LLM：若环境里没有 DEEPSEEK_API_KEY，从仓库根 .env 或 ~/.phone-ctl.env 补 DEEPSEEK_API_KEY/BASE_URL。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
DATA_ROOT="${PHONECTL_DATA:-$HOME/Library/Application Support/phone-ctl}"
LOG_DIR="$DATA_ROOT/logs"
PID_FILE="$LOG_DIR/pids"
PORT="${PHONECTL_HTTP_PORT:-8840}"
MCP_PORT="${PHONECTL_MCP_PORT:-8841}"
AGENT_PORT="${PHONECTL_AGENT_PORT:-8830}"
VISION_PORT="${PHONECTL_VISION_PORT:-8850}"
WITH_AGENT_WEB=1
WITH_VISION=0
for arg in "$@"; do
  case "$arg" in
    --no-agent-web) WITH_AGENT_WEB=0 ;;
    --with-vision) WITH_VISION=1 ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "未知参数: $arg" >&2; exit 2 ;;
  esac
done
mkdir -p "$LOG_DIR"

# ── 1. LLM 环境（/api/chat 与 DSH 会话页都需要；已有环境变量优先）────────────────
if [ -z "${DEEPSEEK_API_KEY:-}" ]; then
  cands=("$ROOT/.env" "$HOME/.phone-ctl.env")
  for f in "${cands[@]}"; do
    [ -f "$f" ] || continue
    while IFS= read -r line; do
      case "$line" in
        DEEPSEEK_API_KEY=*|DEEPSEEK_BASE_URL=*) export "$line" ;;
      esac
    done < "$f"
    [ -n "${DEEPSEEK_API_KEY:-}" ] && { echo "· LLM 环境取自 $f"; break; }
  done
fi
[ -n "${DEEPSEEK_API_KEY:-}" ] || echo "⚠ 未找到 DEEPSEEK_API_KEY（/api/chat 与会话页 LLM 会报未配置）"

port_up() { lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }
wait_http() {  # wait_http URL 超时秒
  local url="$1" t="${2:-30}" i
  for ((i = 0; i < t; i++)); do
    curl -s -m 2 -o /dev/null "$url" && return 0
    sleep 1
  done
  return 1
}
start_bg() {  # start_bg 名称 日志 命令...
  local name="$1" log="$2"; shift 2
  nohup env -u PYTHONPATH "$@" >>"$log" 2>&1 &
  local pid=$!
  echo "$name $pid" >>"$PID_FILE"
  echo "$pid"
}

# ── 2. 控制面 serve（8840）────────────────────────────────────────────────────
if port_up "$PORT"; then
  echo "✔ control 已在运行 http://127.0.0.1:$PORT/"
else
  pid=$(start_bg serve "$LOG_DIR/serve.log" "$PY" -m phonectl serve)
  if wait_http "http://127.0.0.1:$PORT/health" 30; then
    echo "✔ control 已启动 pid=$pid http://127.0.0.1:$PORT/"
  else
    echo "✘ control 启动失败，看 $LOG_DIR/serve.log" >&2; tail -n 15 "$LOG_DIR/serve.log" >&2; exit 1
  fi
fi
TOKEN="$(cat "$DATA_ROOT/token" 2>/dev/null || true)"
export PHONECTL_TOKEN="${PHONECTL_TOKEN:-$TOKEN}"

# ── 3. MCP streamable-http（8841）─────────────────────────────────────────────
if port_up "$MCP_PORT"; then
  echo "✔ mcp 已在运行 http://127.0.0.1:$MCP_PORT/mcp"
else
  pid=$(start_bg mcp "$LOG_DIR/mcp.log" "$PY" -m phonectl mcp)
  ok=0
  for ((i = 0; i < 20; i++)); do port_up "$MCP_PORT" && { ok=1; break; }; sleep 1; done
  if [ "$ok" = 1 ]; then
    echo "✔ mcp 已启动 pid=$pid http://127.0.0.1:$MCP_PORT/mcp"
  else
    echo "✘ mcp 启动失败，看 $LOG_DIR/mcp.log" >&2; tail -n 15 "$LOG_DIR/mcp.log" >&2
  fi
fi

# ── 4. Agent 会话页 Agent Web / DSH（8830）────────────────────────────────────
if [ "$WITH_AGENT_WEB" = 1 ]; then
  URL_FILE="$DATA_ROOT/chat/agent-url.txt"
  if port_up "$AGENT_PORT"; then
    echo "✔ agent-web 已在运行 http://127.0.0.1:$AGENT_PORT/"
  else
    rm -f "$URL_FILE"  # 先清掉上次的入口文件，避免把旧 token 当成本次结果
    pid=$(start_bg agent-web "$LOG_DIR/agent-web.log" bash "$ROOT/scripts/agent-web.sh")
    ok=0
    for ((i = 0; i < 90; i++)); do
      if [ -s "$URL_FILE" ]; then ok=1; break; fi
      sleep 1
    done
    if [ "$ok" = 1 ]; then
      echo "✔ agent-web 已启动 pid=${pid}（入口见下）"
    else
      echo "⚠ agent-web 未拿到入口 URL（可能还在构建/npx 拉包），看 $LOG_DIR/agent-web.log" >&2
      tail -n 15 "$LOG_DIR/agent-web.log" >&2 || true
    fi
  fi
fi

# ── 5. 视觉服务（8850，可选）──────────────────────────────────────────────────
if [ "$WITH_VISION" = 1 ]; then
  if port_up "$VISION_PORT"; then
    echo "✔ vision 已在运行 http://127.0.0.1:$VISION_PORT/health"
  elif ! "$PY" -c "import rapidocr" 2>/dev/null; then
    echo "⚠ vision 跳过：.venv 缺 rapidocr（先 .venv/bin/pip install -r services/vision/requirements.txt）" >&2
  else
    pid=$(start_bg vision "$LOG_DIR/vision.log" "$PY" -m services.vision.app)
    if wait_http "http://127.0.0.1:$VISION_PORT/health" 60; then
      echo "✔ vision 已启动 pid=$pid http://127.0.0.1:$VISION_PORT/health"
    else
      echo "✘ vision 启动失败，看 $LOG_DIR/vision.log" >&2; tail -n 15 "$LOG_DIR/vision.log" >&2
    fi
  fi
fi

# ── 6. 汇总（含本次起成功的 PID，供 scripts/stop-all.sh 用）───────────────────
{
  echo
  echo "── 入口 ─────────────────────────────────"
  echo "设备墙    http://127.0.0.1:$PORT/?token=$PHONECTL_TOKEN"
  echo "MCP       http://127.0.0.1:$MCP_PORT/mcp"
  if [ "$WITH_AGENT_WEB" = 1 ] && [ -s "$DATA_ROOT/chat/agent-url.txt" ]; then
    echo "Agent会话 $(cat "$DATA_ROOT/chat/agent-url.txt")"
  fi
  echo "（token 也在 $DATA_ROOT/token；日志 $LOG_DIR/）"
} | tee -a "$PID_FILE"
echo "(PID 已记入 $PID_FILE)"
