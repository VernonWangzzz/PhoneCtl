# Contributing to PhoneCtl

Thanks for your interest! Issues and pull requests are welcome.

## 开发环境

```bash
python3.13 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest -q
```

- 提交前请保证 `pytest` 全绿（不需要真机的单元测试都在 `tests/`；真机相关用例会按环境自动跳过）。
- 代码主要模块见 `docs/developer.md`（代码地图、数据流、扩展点、测试地图）。
- 新增依赖请在 `docs/oss-choices.md` 登记版本/许可/来源，并同步 `THIRD_PARTY_LICENSES.md`（如随包分发）。
- 请不要提交：`.env`、任何 token/密钥/私钥、构建产物（`dist/`、`.venv/`、`node_modules/`、`*.apk` 等，见 `.gitignore`）。
- 提交信息请用简洁的英文/中文说明"做了什么、为什么"；涉及 UI 的改动请附截图或说明验证方式。

## Pull Request

1. Fork 并基于 `main` 开分支。
2. 保持改动聚焦；新增行为请附带测试。
3. 在 PR 描述里写清楚验证方式（跑过哪些测试/在什么设备上验证）。

## 报告问题

请提供：操作系统与 Python 版本、设备型号/系统版本（无需提供真实序列号/UDID）、复现步骤、期望与实际结果、相关日志（注意先脱敏）。
