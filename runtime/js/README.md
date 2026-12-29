# runtime/js

统一 JS API 层 + JS 兼容别名层 + `*.d.ts` 类型声明。

- Android APK / IDEA 插件（USB 主机侧）：Rhino (MPL-2.0)
- iOS 脱机 / 桌面 Node（可选）：JavaScriptCore / Node
- 语义对齐常见手机自动化 JS 引擎（节点/图色/OCR/设备/UI/文件/日志/定时）

## `phonectl.d.ts`（Agent JS 类型声明）

- 内容与 `agents/android/app/src/main/java/io/phonectl/agent/JsRuntime.kt` 一一对应：
  - 全局便捷函数（`JS_PRELUDE`）：`find / waitFor / click / clickText / waitText / longTap / text / press / launch / setClipboard / getClipboard / openUrl / pushGallery / filePush / filePull / fileList / fileDelete / sleep / screenText / currentPackage / findColor / findMultiColor / clickColor / showFloat / updateFloat / hideFloat / toast / showHtml / ocr / ocrText / findImage`
  - `device` 桥（`JsHost` 原生方法 30 个，JSON 字符串/布尔返回）
  - `params`（`phonectl js --params` / run 接口入参）、`console.log`
  - 类型：`PhonectlNodeSelector`（含 `textContains/contains/text_contains`、`textMatches/regex/text_matches`、`desc/descContains`、`className/class`、`excludeText/exclude_text` 别名）、`PhonectlNode`、`PhonectlColorHit`、`PhonectlColorOffset`、`PhonectlOcrBlock`、`PhonectlImageHit`、`PhonectlFileEntry`、`PhonectlFloatButton`
- 用法：
  ```js
  /// <reference path="path/to/phonectl.d.ts" />
  ```
  或 tsconfig：`{ "files": ["phonectl.d.ts", "main.js"], "compilerOptions": { "allowJs": true, "checkJs": true, "target": "ES5" } }`
- 运行时是 Rhino + ES5：无 `Promise/fetch/let/const/class/箭头函数/模板字符串`；`console` 只有 `log`。
- `tests/test_js_types.py` 会从 `JsRuntime.kt` 解析 `JS_PRELUDE` 全部全局函数与 `JsHost` 全部桥方法，断言 d.ts 全部声明（防漂移）。
- 实测（2026-12-23，TypeScript 5.6.3）：`tsc --noEmit --strict --target ES5 --lib ES5 phonectl.d.ts` 通过；`examples/scripts/*.js` 以 `--allowJs --checkJs` 在 `ES5`（无 DOM）与 `ES5,DOM` 两种 lib 下均通过；故意错用（`clickText(123)`、`ocr({bad:1})`、对 `find().value` 调 `toFixed`）被正确报错。

状态：`phonectl.d.ts` 已完成（Android Agent Rhino 桥）；JS 兼容别名已加入（`runtime/js/compat_aliases.js` 主机侧 + Android `JsRuntime.kt` prelude），详见下文「JS 兼容别名」。

## 主机侧 JS（`phonectl host-js`，2026-12-23）

脚本在电脑上用 **Node** 执行，通过 `runtime/js/host_bridge.js` 的同步 JSON-line RPC 回调 `phonectl` 的驱动/感知链，
直接操作本机已连接的设备（iOS WDA / Android adb/Agent 设备 / PC / Web 驱动），**不需要 Agent，也不依赖设备端 Rhino**：

```bash
phonectl host-js --device <device_id> --file script.js --params '{"a":1}' --timeout 60 [--json]
phonectl host-js --device <device_id> --source 'console.log(screenText()); clickText("设置"); "ok";'
# 也可 echo 'script' | phonectl host-js --device <device_id>
```

- 实现：`phonectl/js_host.py`（`HostJsRunner`，RPC 处理 + 超时杀进程 + logs/result/duration/rpcs 汇总）+ `runtime/js/host_bridge.js`（Node `vm` + stdin/stdout 同步 RPC；沙箱白名单无 require/process/fs）。需要 Node.js（`PHONECTL_NODE` 可指定路径，缺 node 报 `node_not_found`）。
- API 子集（同名同语义，坐标归一化 0..1；`params` 来自 `--params`）：`console.log`、`sleep(ms)`、`tap(x,y)`、`swipe(x1,y1,x2,y2,ms?)`、`longTap(x,y,ms?)`（= 原地 swipe 长按）、`text(str)`、`press(key)`、`launch(bundle)`、`screenshot()`（PNG base64）、`screenText()`、`screenSize()`（返回 `{width,height}`）、`find(sel, timeoutMs?)`、`waitFor(sel, 6000)`、`click(sel, 3000)`、`clickText(text, 6000)`、`waitText(text, 6000)`、`ocr(lang?)`、`ocrText(lang?)`；选择器字段同 `phonectl.d.ts`（`text/textContains/contains/text_contains/textMatches/regex/text_matches/desc/descContains/id/className/class/clickable/enabled/visible/excludeText`）。
- 与设备端 Android JS 的差异：没有 `device.*` Java 桥 / `filePush/filePull/fileList` / 悬浮窗 / 剪贴板 / `findColor/findMultiColor/findImage`；`clickText/waitText` 只匹配无障碍树文本（精确优先、其次包含），不走 OCR 兜底；`ocr()` 走主机 Vision（仅 macOS，失败抛错）。
- 超时：`--timeout`（默认 60s）到点 Python 直接 kill Node 进程（`while(true){}` 也能终止），返回 `ok=false, error="timeout: ..."`；已发出的设备操作不回滚。
- 实测（2026-12-23）：`tests/test_js_host.py` 4 passed（FakeDriver 全 API 映射/选择器/未命中/超时杀进程/语法与运行时错误/CLI `--source/--file/--params/--json` 与退出码）；真机 Android adb 设备 `phonectl host-js --device R5CX00FAKE01 --source 'var t=screenText(); console.log("screen len="+t.length); t.length;'` → `[log] screen len=143`、`ok result=143 duration_ms=2234 rpcs=1`；同机 iPhone WDA 当时 `pua_unreachable`（设备侧服务未就绪，错误原样返回，未执行任何操作）。


## JS 兼容别名（2026-12-23）

- 单一来源：`runtime/js/compat_aliases.js`（ES5），`host_bridge.js` 在 vm sandbox 中注入；Android `JsRuntime.kt` prelude 同步提供同名函数（`tests/test_compat_aliases.py` 校验两侧）。
- 别名映射：`logd/logi/logw/loge/oge` → `console.log`（主机写日志流；Android 写 `device.log`）；`toast`（Android 真 Toast；主机日志 `[toast]`）；`back()`→`press('BACK')`；`home()`→`press('HOME')`；`launchApp(pkg)`→`launch(pkg)`；`getPackageName()`→`currentPackage()`；`setText/inputText`→`text()`；`clickColor` 组合 `findColor` + `tap`。
- host-js 新增能力（与 Android 同名）：`currentPackage()`（驱动无 `current_package` 方法时明确 `not_supported`）、`findColor/findMultiColor/findImage/clickColor`（主机截图 + `phonectl/image_ops.py`，ROI 用 `[x,y,w,h]`，返回 found/x/y/nx/ny/width/height 或 null）；`clipboard_get/set/open_url` 驱动无方法时同样 `not_supported`。
- 主机侧仍无：`showFloat/showHtml/updateFloat/hideFloat`、`filePush/filePull/fileList/fileDelete`、`pushGallery`、`setClipboard/getClipboard`（驱动无方法时明确报错；Android 端已有）。
- host-js `ocr()` 有独立超时（env `PHONECTL_HOST_JS_OCR_TIMEOUT`，默认 2s），超时返回 `ocr_timeout`，避免本机 Vision 异常拖死整个脚本。
