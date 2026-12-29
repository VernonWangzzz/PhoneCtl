PY := .venv/bin/python
PIP := .venv/bin/pip

.PHONY: install test lint serve clean

install:
	$(PIP) install -e ".[dev]"

test:
	$(PY) -m pytest -q

lint:
	$(PY) -m compileall -q phonectl

serve:
	$(PY) -m phonectl serve

clean:
	rm -rf .pytest_cache __pycache__ phonectl/__pycache__ tests/__pycache__

.PHONY: test-android ci-check
GRADLE ?= $(firstword $(wildcard $(HOME)/.gradle/wrapper/dists/gradle-8.13-bin/*/gradle-8.13/bin/gradle))
test-android:
	@if [ -n "$(GRADLE)" ] && [ -x "$(GRADLE)" ]; then cd agents/android && "$(GRADLE)" --no-daemon -q testDebugUnitTest -PphonectlToken=$${PHONECTL_TOKEN:-}; \
	elif [ -x agents/android/gradlew ]; then cd agents/android && ./gradlew --no-daemon -q testDebugUnitTest -PphonectlToken=$${PHONECTL_TOKEN:-}; \
	else echo "skip: 未找到 gradle/gradlew（M15 起，需 Android SDK）"; fi

ci-check: lint test test-android
	@echo "ci-check ok"

# 与 .github/workflows/ci.yml 等价的本地门禁（清环境变量 + 全量测试 + Android 单测）
ci:
	bash scripts/ci.sh
