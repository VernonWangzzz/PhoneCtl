# Web 自动化驱动（CDP）

`phonectl/devices/drivers/web.py` 通过 Chrome DevTools Protocol 直接驱动任意 Chrome/Chromium 页面（零 Playwright 依赖，仅 httpx + websockets）。

## 启动方式

```bash
# 1) 启动带远程调试端口的 Chrome（示例 headless；也可用你自己的 Chrome，需 --remote-debugging-port）
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --headless=new --remote-debugging-port=9222 --user-data-dir=/tmp/cdp-prof \
  --remote-allow-origins='*' --no-first-run about:blank

# 2) 让 phone-ctl 发现 web 驱动
export PHONECTL_WEB_CDP_URL=http://127.0.0.1:9222
phonectl devices          # 显示 web-<target_id> 设备（platform=web）
```

也可在 Python 中直接：

```python
from phonectl.devices.drivers.web import WebCdpDriver
d = WebCdpDriver("http://127.0.0.1:9222")
dev = d.list_devices()[0]
d.launch(dev.id, "https://example.com/")
obs = d.observe(dev.id)       # DOM 可交互节点 + 页面文本
d.tap(dev.id, 0.5, 0.5)       # 归一化坐标（CSS px 的 window.innerWidth/Height）
d.type_text(dev.id, "hello")  # Input.insertText（无焦点时自动聚焦第一个输入框）
d.swipe(dev.id, 0.5, 0.8, 0.5, 0.2)
png = d.screenshot(dev.id)    # PNG；screenshot_jpeg 亦可
d.press(dev.id, "back")       # back / home / enter / tab / escape
```

## Driver 接口实现

- `list_devices`：`GET /json` 中所有 `type=page` target → `Device(id="web-<target_id>", platform="web", name=title/url, meta={url,target_id,cdp})`
- `observe`：Runtime.evaluate 采集可见 `button,a,input,textarea,select,[role=button],[onclick]`，节点 `{type,label,value,id,rect:[x,y,w,h]}`，页面文本 `screen_text` 含 title/url/body innerText（截断 5000），宽高 `window.innerWidth/innerHeight`
- `tap/swipe`：`Input.dispatchMouseEvent`（支持归一化坐标，按 innerWidth/Height 换算）
- `type_text`：聚焦元素后 `Input.insertText`
- `press`：back→`history.back()`，home→navigate about:blank，enter/tab/escape/space→`Input.dispatchKeyEvent`
- `launch`：页面内 `Page.navigate` 到 URL（无 scheme 自动补 https://）
- `screenshot/screenshot_jpeg`：`Page.captureScreenshot`（png/jpeg+quality）
- 未设置 `PHONECTL_WEB_CDP_URL` 时 factory 不装配 web 驱动；构造空 URL 时 `list_devices()` 返回空
- 每个操作短连接 CDP WebSocket（`max_size=None`），超时/协议错误统一转 `DriverError`

## 限制（如实）

- 只支持 Chrome/Chromium CDP；Firefox/Safari 未支持
- 坐标基于 CSS 像素（window.innerWidth/Height），高 DPR 下截图物理像素更大但归一化点按仍正确；不处理 iframe/shadow DOM 内节点
- `screenshot` 截取当前 target 视口（非整页 fullPage）；滚动用 swipe 模拟鼠标拖动（非滚轮事件）
- `type_text` 依赖当前焦点元素；富文本编辑器/特殊组件可能需要扩展
- 平台 `pc`（macOS Accessibility/Windows UIA）尚未实现
