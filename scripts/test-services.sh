#!/usr/bin/env bash
# 起临时 Postgres/Redis 容器并带 env 跑命令（测试/集成用）；退出自动清理。
# 用法：bash scripts/test-services.sh .venv/bin/python -m pytest -q tests/test_db_layer.py
#      KEEP_SERVICES=1 保留容器（调试用；记得手动 docker rm -f pc-pg-test pc-redis-test）
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PG_PORT="${PC_TEST_PG_PORT:-55432}"
REDIS_PORT="${PC_TEST_REDIS_PORT:-56379}"
PG_NAME=pc-pg-test
REDIS_NAME=pc-redis-test
cleanup() {
  if [ "${KEEP_SERVICES:-0}" != "1" ]; then
    docker rm -f "$PG_NAME" "$REDIS_NAME" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

if ! command -v docker >/dev/null 2>&1; then
  echo "需要 docker（本机 colima/Docker Desktop）" >&2
  exit 2
fi
docker rm -f "$PG_NAME" "$REDIS_NAME" >/dev/null 2>&1 || true
docker run -d --rm --name "$PG_NAME" \
  -e POSTGRES_PASSWORD=pgpass -e POSTGRES_USER=phonectl -e POSTGRES_DB=phonectl \
  -p "127.0.0.1:${PG_PORT}:5432" postgres:16-alpine >/dev/null
docker run -d --rm --name "$REDIS_NAME" -p "127.0.0.1:${REDIS_PORT}:6379" redis:7-alpine >/dev/null

for _ in $(seq 1 60); do
  if docker exec "$PG_NAME" pg_isready -U phonectl >/dev/null 2>&1; then break; fi
  sleep 0.5
done
docker exec "$PG_NAME" pg_isready -U phonectl >/dev/null
docker exec "$REDIS_NAME" redis-cli ping >/dev/null

export PHONECTL_TEST_POSTGRES_DSN="postgresql://phonectl:pgpass@127.0.0.1:${PG_PORT}/phonectl"
export PHONECTL_TEST_REDIS_URL="redis://127.0.0.1:${REDIS_PORT}"
echo "== 测试服务就绪：$PHONECTL_TEST_POSTGRES_DSN / $PHONECTL_TEST_REDIS_URL"
cd "$ROOT"
"$@"
