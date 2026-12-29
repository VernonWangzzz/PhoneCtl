# sdk/python — phone-ctl Python SDK

同步 REST/SSE 客户端（仅依赖 `httpx`）。源码 `phonectl_sdk/__init__.py`。

```bash
pip install -e sdk/python        # 或：PYTHONPATH=sdk/python python your.py
```

```python
from phonectl_sdk import PhoneCtlClient, PhoneCtlError

c = PhoneCtlClient("http://127.0.0.1:8840", "your-token")
c.health(); c.devices(); c.observe("a1b2c3d4e5f60718"); c.screenshot("a1b2c3d4e5f60718")
c.tap("a1b2c3d4e5f60718", 0.5, 0.5); c.tap_text("R5CX00FAKE01", "设置")
r = c.run_flow("android-settings", "R5CX00FAKE01"); c.wait_run(r["run_id"])
c.run_script("android-a1b2c3d4e5f60718", "params.a * 2", params={"a": 21})
c.call_agent("android-a1b2c3d4e5f60718", "file.list", {"path": ""})
c.save_group("工作机", ["R5CX00FAKE01"]); c.group_script("工作机", source="console.log(1)")
for ev in c.chat("观察当前屏幕", dry_run=True):
    print(ev)
```

覆盖：`health/devices/device/observe/screenshot/tap/swipe/tap_text/type_text/stream_url`、`run_flow/run_status/wait_run/run_report`、`targets/set_alias/delete_alias/save_group/delete_group`、`group_action/group_run/group_script`、`agents/agent/call_agent/run_script/agent_events`、`ui_templates/save_ui_template/get_ui_template/delete_ui_template`、`chat`（SSE 生成器）/`chat_run`；错误抛 `PhoneCtlError(status_code, detail)`。

## 验证（2026-12-22）

- `tests/test_sdk_python.py` 3 个（MockTransport：header/路径/body/404 错误/脚本/SSE 解析）
- 真实 8840 smoke：`health/devices/targets/agents` 正常；`call_agent file.list` 返回 base 目录；`run_script` → finished result 42 logs `['py-sdk']`；`chat_run(template=observe_all, dry_run=True)` → `list_devices/observe_many → answer → done`，`{ok:true, dry_run:true, devices:['a1b2c3d4e5f60718'], tokens_used:7686}`；`max_tokens=2000` 时第 1 步 `token_budget_exceeded`（tokens_used=2155，未执行工具）

