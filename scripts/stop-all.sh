#!/usr/bin/env bash
# phone-ctl 一键停止：按 $DATA_ROOT/logs/pids 结束 start-all.sh 起的 serve/mcp/agent-web/vision。
# 用法: scripts/stop-all.sh [--force]   # --force 额外按端口 8840/8841/8830/8850 找残留进程
# 安全：只杀命令行匹配 phonectl / agent-web.sh / dsh / apps/cli/src/bin.ts / services.vision 的进程树，不误伤别的服务。
set -uo pipefail

DATA_ROOT="${PHONECTL_DATA:-$HOME/Library/Application Support/phone-ctl}"
PID_FILE="$DATA_ROOT/logs/pids"
FORCE=0
[ "${1:-}" = "--force" ] && FORCE=1

# 递归列出所有子孙 PID（pnpm → sh → node 这种多层子进程要收干净，否则端口一直被占）
descendants() {
  local parent="$1" kids k
  kids="$(ps -eo pid=,ppid= 2>/dev/null | awk -v p="$parent" '$2==p{print $1}')"
  for k in $kids; do
    descendants "$k"
    echo "$k"
  done
}

safe_kill() {  # safe_kill PID
  local pid="$1" cmd tree p alive
  kill -0 "$pid" 2>/dev/null || return 0
  cmd="$(ps -o command= -p "$pid" 2>/dev/null || true)"
  case "$cmd" in
    *phonectl*|*agent-web.sh*|*dsh*|*apps/cli/src/bin.ts*|*services.vision*)
      tree="$(descendants "$pid" | tr '\n' ' ') $pid"
      # 先子后父发 TERM
      for p in $tree; do kill -TERM "$p" 2>/dev/null || true; done
      for _ in 1 2 3 4 5; do
        alive=0
        for p in $tree; do kill -0 "$p" 2>/dev/null && alive=1; done
        if [ "$alive" = 0 ]; then echo "  stopped pid=$pid (tree: $(echo $tree))"; return 0; fi
        sleep 1
      done
      for p in $tree; do kill -KILL "$p" 2>/dev/null || true; done
      echo "  killed pid=$pid (tree: $(echo $tree))"
      ;;
    "") : ;;
    *) echo "  skip pid=${pid}（不是 phone-ctl 进程: ${cmd:0:60}）" ;;
  esac
}

if [ -f "$PID_FILE" ]; then
  # 只取每行形如 "<name> <pid>" 的条目（bash 3.2 没有 mapfile，用 while read）
  while read -r pid; do
    [ -n "$pid" ] && safe_kill "$pid"
  done < <(awk '/^[a-z-]+ [0-9]+$/{print $2}' "$PID_FILE" 2>/dev/null | awk '!seen[$0]++')
else
  echo "没有 ${PID_FILE}（start-all.sh 没起过或日志被清）"
fi

# 默认也按端口扫一遍（老进程/手工起的 serve 不在 pids 文件里时也能停掉；safe_kill 会核对命令行）
# --force 保留为兼容参数
for port in "${PHONECTL_HTTP_PORT:-8840}" "${PHONECTL_MCP_PORT:-8841}" "${PHONECTL_AGENT_PORT:-8830}" "${PHONECTL_VISION_PORT:-8850}"; do
  while read -r pid; do
    [ -n "$pid" ] && safe_kill "$pid"
  done < <(lsof -nP -tiTCP:"$port" -sTCP:LISTEN 2>/dev/null || true)
done
: "$FORCE"

# 兜底：进程树万一被 pnpm/sh 重新挂到 init 下，按命令行特征再清一遍 DSH 会话页残留
pkill -f "scripts/agent-web.sh" 2>/dev/null || true
pkill -f "apps/cli/src/bin.ts --profile web" 2>/dev/null || true
pkill -f "third_party/dsh dsh --profile web" 2>/dev/null || true
rm -f "$PID_FILE" "$DATA_ROOT/chat/agent-url.txt"
echo "done（端口监听数：$(for p in 8840 8841 8830 8850; do printf '%s=%s ' "$p" "$(lsof -nP -iTCP:$p -sTCP:LISTEN 2>/dev/null | tail -n +2 | wc -l | tr -d ' ')"; done)）"
