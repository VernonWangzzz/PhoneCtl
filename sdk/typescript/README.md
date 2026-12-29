# sdk/typescript — phone-ctl JavaScript/TypeScript SDK

零依赖 ESM（Node 18+ / 浏览器 fetch）。源码 `phonectl.mjs`，类型声明 `phonectl.d.ts`。

```ts
import { PhoneCtlClient, PhoneCtlError } from "./phonectl.mjs";
const c = new PhoneCtlClient("http://127.0.0.1:8840", "your-token");
await c.health(); await c.devices();
await c.tap("R5CX00FAKE01", 0.5, 0.5);
const r = await c.runScript("android-a1b2c3d4e5f60718", "params.a * 2", { params: { a: 21 } });
for await (const ev of c.chat("观察屏幕", { dryRun: true })) console.log(ev);
const { events, done } = await c.chatRun(null, { template: "observe_all", devices: "all", dryRun: true });
```

方法：`health/devices/device/observe/screenshot/tap/swipe/tapText/typeText/runFlow/runStatus/waitRun/runReport/targets/setAlias/saveGroup/deleteGroup/groupAction/groupScript/agents/callAgent/runScript/uiTemplates/saveUiTemplate/deleteUiTemplate/chat(AsyncGenerator)/chatRun/streamUrl`。

验证：`node sdk/typescript/test_sdk.mjs`（内置 http mock server，检查 header、路径、JSON body、404 错误、runScript、chat SSE 与 done、streamUrl）→ `node sdk ok: health/devices/tap/error/runScript/chat SSE`。
