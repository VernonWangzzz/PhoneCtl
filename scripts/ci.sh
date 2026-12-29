#!/usr/bin/env bash
# 本地/任意 CI 可复用的回归门禁：与 .github/workflows/ci.yml 等价的最小集合。
# 用法：bash scripts/ci.sh            # 全量（Python + OpenAPI 契约 + Android 单测）
#       SKIP_ANDROID=1 bash scripts/ci.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [ -x .venv/bin/python ]; then
  PY=".venv/bin/python"
else
  PY="${PYTHON:-python3}"
fi

# 清掉本机 shell 里可能残留的 LLM/视觉/代理环境变量，避免测试结果受环境影响
unset DEEPSEEK_API_KEY DEEPSEEK_BASE_URL \
      PHONECTL_LLM_API_KEY PHONECTL_LLM_BASE_URL PHONECTL_LLM_MODEL \
      PHONECTL_VISION_URL PHONECTL_PROXIES PHONECTL_TOKEN PHONECTL_SCRIPT_KEY \
      PHONECTL_VLM_ENABLED PHONECTL_VLM_API_KEY PHONECTL_VLM_BASE_URL PHONECTL_VLM_MODEL \
      PHONECTL_PC_DRIVER PHONECTL_WEB_CDP_URL PHONECTL_TENANT_DB PHONECTL_CLOUD_DB \
      PHONECTL_BILLING_DB PHONECTL_AUDIT_DB PHONECTL_LICENSE_DB PHONECTL_MARKET_DB 2>/dev/null || true

echo "== [1/3] lint: compileall"
"$PY" -m compileall -q phonectl

echo "== [2/3] pytest -q (含 tests/test_openapi_contract.py 契约门禁)"
"$PY" -m pytest -q

if [ "${SKIP_ANDROID:-0}" = "1" ]; then
  echo "== [3/3] Android 单测：已跳过（SKIP_ANDROID=1）"
else
  echo "== [3/3] Android Agent JVM 单测"
  PY="$PY" make test-android
fi

echo "ci ok"
