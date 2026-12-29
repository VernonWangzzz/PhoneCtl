# third_party/dsh — DeepSeek Harness（上游固定版本）

- 上游：https://github.com/deepseek-ai/deepseek-harness
- 许可：MIT
- 固定版本：npm `@deepseek-ai/dsh@0.4.0-alpha.1` / 上游 commit `e018ed8b99eca2bef24dcd5299146e4e9ab002c4`
- 用途：PhoneCtl Agent 会话页（`phonectl agent-web` / `scripts/agent-web.sh`）的运行与前端底包。
- 本仓库**不随仓库分发上游完整源码**：源码态默认用 `npx @deepseek-ai/dsh@0.4.0-alpha.1`；打包版由
  `packaging/desktop/prepare_agent.py` 按 `packaging/desktop/agent.lock.json` 安装并装配客户端插件。
- 本 fork 的自有改动只有客户端插件包：源码在 `packaging/desktop/agent/plugin/ui-phone-ctl/`
  （`@deepseek-ai/dsh-client-ui-phone-ctl`，MIT），负责隐藏编码向入口、品牌/文案替换与设备状态条。
- 如需完整 fork 源码本地调试（可选）：

  ```bash
  git clone https://github.com/deepseek-ai/deepseek-harness third_party/dsh
  git -C third_party/dsh checkout e018ed8b99eca2bef24dcd5299146e4e9ab002c4
  # 前置：Node ^24.22.3（或 >=26.13.1）、corepack enable（pnpm）
  # 把 packaging/desktop/agent/plugin/ui-phone-ctl 拷入 packages/client/ui-phone-ctl，按上游文档补 project reference 后：
  pnpm install --frozen-lockfile && pnpm run build
  ```

  完整构建产物不入 git（见 `.gitignore`）。

## 升级步骤

1. 更新固定版本与 commit（`packaging/desktop/agent.lock.json` 与本文）；打包态跑 `prepare_agent.py` 重装。
2. 对照 `profiles/agent-web/phone-ctl.patch.yml.tpl` 检查已裁剪条目 id（`mcp-manager` / `workspace-controller` / `preset-*` / `ui-*` / `session-log-deepseek` / `product-analytics`）是否仍存在。
3. 回归：起 `scripts/agent-web.sh` 或打包版「Agent 会话」→ 新会话默认手机控制模式 → 工具仅 `mcp__phone-ctl__*` → 确认无 shell/文件面板与遥测外联。

## 已知注意

- 不要设 `DEEPSEEK_BASE_URL=https://api.deepseek.com`（DSH 用 Anthropic 兼容路由，默认 `https://api.deepseek.com/anthropic`）。
- `session-log-deepseek` 默认上传会话日志、`product-analytics` 为产品埋点：必须在 patch 中关闭。
