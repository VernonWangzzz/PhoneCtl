# sdk/java — 零依赖 Java SDK（JDK 17+）

不依赖第三方库：`java.net.http.HttpClient` + 内置最小 JSON（`io.phonectl.Json`）。源码 3 个类：
`PhoneCtlClient`、`PhoneCtlError`、`Json`。

## 编译与测试

```bash
mkdir -p /tmp/java-sdk-classes
javac -d /tmp/java-sdk-classes $(find sdk/java/src sdk/java/test -name '*.java')
java -cp /tmp/java-sdk-classes io.phonectl.TestSdk
# → java sdk ok: health/devices/observe/screenshot/tap/runFlow/waitRun/report/agents/script/uiTemplates/error

# 真实控制面 smoke（只读）
java -cp /tmp/java-sdk-classes io.phonectl.TestSdk http://127.0.0.1:8840 <token>
# → java sdk real ok: health=0.1.0 devices=3 groups=[aliases, groups]
```

## 用法

```java
import io.phonectl.*;
import java.util.*;

PhoneCtlClient c = new PhoneCtlClient("http://127.0.0.1:8840", System.getenv("PHONECTL_TOKEN"));
Object health = c.health();                 // Map<String,Object>
Object devices = c.devices();               // List<Map>
Object obs = c.observe("dev-1");            // Map（screen_text/nodes/...）
byte[] png = c.screenshot("dev-1");         // 原始图片字节（PNG/JPEG）
c.tap("dev-1", 0.5, 0.5, true);
c.swipe("dev-1", 0.5, 0.8, 0.5, 0.2, 300, true);
c.tapText("dev-1", "提交", "auto");
c.typeText("dev-1", "hello");
Object run = c.runFlow("demo", "dev-1", Map.of("k", "v"));
Map<String,Object> done = c.waitRun(((Number)((Map<?,?>)run).get("run_id")).longValue() + "", 60000, 500);
String report = c.runReport("run-id");
Object called = c.callAgent("agent-1", "file.list", Map.of("path", ""), 30); // 自动解包 result
c.runScript("agent-1", "params.a*2", null, Map.of("a", 21), 10, false);
c.saveGroup("team", List.of("d1", "d2"), false);
c.groupAction("team", List.of("d1"), "tap", Map.of("x", 0.5, "y", 0.5), 300);
c.groupScript("team", "console.log('hi'); true", null, null, List.of("d1"), 10, false, 4);
c.targets(); c.setAlias("dev-1", "测试机"); c.agents(); c.uiTemplates();
```

- 认证：构造参数 token 自动加到 `X-PhoneCtl-Token`；为空时不带（控制面返回 401 时抛 `PhoneCtlError(status=401, detail=...)`）
- 错误：非 2xx 抛 `PhoneCtlError`（含 `status`/`detail`，detail 解析自服务端 JSON 的 `detail` 字段）
- `callAgent` 若响应含 `result` 自动返回 `result` 值；超时时间按 `timeoutSec + 5s`
- JSON 解析返回 `Map<String,Object>`（数字为 `Long`/`Double`）或 `List<Object>`

## 测试与覆盖

- `sdk/java/test/io/phonectl/TestSdk.java`：内置 `HttpServer` mock，覆盖 health/devices/observe/screenshot 字节/tap 请求体/runFlow/waitRun/report/groups/callAgent 解包/runScript 请求体/uiTemplates/groupAction/404 PhoneCtlError/无 token 401，以及真实控制面 smoke（health/devices/groups）
- `tests/test_java_sdk.py` 2 passed：javac 编译 + mock 套件运行断言、文件与 README 检查

## 未实现（如实）

- 未实现 SSE 流式 `chat()`（Java 侧只覆盖 REST/JSON/二进制；SSE 可用 Python/TS SDK 或自行读 `/api/chat` 的 `data:` 行）
- 未提供 Maven/Gradle 发布物（直接源码编译）；非 openapi-generator 自动生成，接口与 TS SDK 手工对齐
