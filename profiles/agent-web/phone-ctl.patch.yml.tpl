# phone-ctl Agent 会话页：DeepSeek Harness Web 组合层模板
# 由 scripts/agent-web.sh 渲染占位符后写入 $DATA_ROOT/chat/phone-ctl.patch.yml（0600）。
# 启动：dsh --profile web --patch <渲染后的文件> --no-open --port 8830

# 1) MCP：接入 phone-ctl 工具
- id: mcp-manager
  inject:
    - credentials
  config:
    servers:
      phone-ctl:
        transport: streamable-http
        url: __MCP_URL__
        headers:
          X-PhoneCtl-Token: __PHONECTL_TOKEN__
        enabled: true

# 2) 关闭遥测 / 会话日志上传（含「反馈」触发的 OTel 会话日志上传）
- id: session-log-deepseek
  config:
    enabled: false
- id: session-telemetry-otel
  config:
    mode: DISABLED
- id: product-analytics
  config:
    enabled: false
- id: desktop-product-telemetry
  disabled: true

# 3) 固定 workspace 根目录（首次创建工作区的 Documents 覆盖，避免写到 ~/Documents/deepseek-harness）
- id: workspace-controller
  config:
    documentsDirectory: __WORKSPACE_ROOT__

# 4) 只保留 phone-ctl 模式（默认且禁用内置编码/聊天模式）
- id: agent-preset-registry
  config:
    default: phone-ctl
- id: preset-standard
  disabled: true
- id: preset-chat
  disabled: true
- id: preset-ptc
  disabled: true
- id: preset-minimal
  disabled: true
- id: preset-cordis
  disabled: true
- insert:
    - id: preset-phone-ctl
      name: '@deepseek-ai/dsh-agent-preset'
      config:
        id: phone-ctl
        order: 0
        plugins:
          - id: persona
            name: '@deepseek-ai/dsh-persona'
            config:
              prefix: |
                你是 phone-ctl 手机控制助手，只通过 mcp__phone-ctl__* 工具查看和操作手机。
                规则：先用 list_devices 确认设备；先 observe 看屏幕；优先 tap_text 按文字点按，定位失败不要盲点；写操作前说明并在用户要求不确定时先问；多设备群控前先列出设备并确认；无法继续就询问用户。
              complete: true
              includeRuntimeContext: false
          - id: latest-reminder
            name: '@deepseek-ai/dsh-latest-reminder'
          - id: tool-registry-native
            name: '@deepseek-ai/dsh-tool-registry-native'
            config:
              allow:
                - mcp__phone-ctl__devices_list
                - mcp__phone-ctl__list_devices
                - mcp__phone-ctl__observe
                - mcp__phone-ctl__observe_many
                - mcp__phone-ctl__find
                - mcp__phone-ctl__tap_text
                - mcp__phone-ctl__tap_text_many
                - mcp__phone-ctl__broadcast_action
                - mcp__phone-ctl__tap_xy
                - mcp__phone-ctl__swipe
                - mcp__phone-ctl__type_text
                - mcp__phone-ctl__wait_text
                - mcp__phone-ctl__run_flow
                - mcp__phone-ctl__run_status
                - mcp__phone-ctl__flows_list
                - mcp__phone-ctl__screenshot
                - mcp__phone-ctl__record_start
                - mcp__phone-ctl__record_stop
                - mcp__phone-ctl__runs_diff
          - id: skill-filesystem
            name: '@deepseek-ai/dsh-skill-filesystem'
            config:
              includeDefaultRoots: false
              customSkillDirs:
                - __SKILLS_DIR__
          - id: tool-skill
            name: '@deepseek-ai/dsh-tool-skill'
          - id: compaction
            name: cordis:group
            group: true
            isolate:
              compaction: true
            config:
              - id: compaction-basic
                name: '@deepseek-ai/dsh-compaction-basic'
              - id: command-compact
                name: '@deepseek-ai/dsh-command-compact'

# 5) 去掉编码向面板/入口（保留 ui-workspace / ui-context-menu 等被会话 UI 依赖的基础服务）
- id: ui-sidebar-files
  disabled: true
- id: ui-sidebar-terminal
  disabled: true
- id: ui-sidebar-browser
  disabled: true
- id: ui-sidebar-documentpreview
  disabled: true
- id: ui-code-viewer
  disabled: true
- id: ui-deliverables
  disabled: true
- id: ui-jobs
  disabled: true
- id: ui-cua
  disabled: true
- id: ui-open-in-app
  disabled: true
