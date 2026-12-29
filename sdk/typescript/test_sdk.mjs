// 自包含验证：内置 http mock server 检查 headers/路径/错误/SSE。
import http from "node:http";
import assert from "node:assert/strict";
import { PhoneCtlClient, PhoneCtlError } from "./phonectl.mjs";

const sse = [
  'data: {"type":"assistant","content":"思考"}\n\n',
  'data: {"type":"tool","name":"observe_many","ok":true}\n\n',
  'data: {"type":"done","ok":true,"answer":"完成","dry_run":true,"tokens_used":9,"devices":["d1"]}\n\n',
].join("");
let saw = [];
const server = http.createServer((req, res) => {
  let body = "";
  req.on("data", c => (body += c));
  req.on("end", () => {
    saw.push({ method: req.method, url: req.url, token: req.headers["x-phonectl-token"], body });
    const json = (code, obj) => { res.writeHead(code, { "content-type": "application/json" }); res.end(JSON.stringify(obj)); };
    if (req.url === "/health") return json(200, { ok: true, version: "0.1" });
    if (req.url === "/devices") return json(200, [{ id: "d1", state: "ready" }]);
    if (req.url === "/devices/d1/tap") return json(200, { ok: true });
    if (req.url === "/devices/nope") return json(404, { detail: "unknown_device" });
    if (req.url === "/api/chat") { res.writeHead(200, { "content-type": "text/event-stream" }); res.end(sse); return; }
    if (req.url === "/agents/android-1/scripts/run") return json(200, { script_id: "s1", state: "finished", result: 42 });
    json(404, { detail: "not_found" });
  });
});
await new Promise(r => server.listen(0, "127.0.0.1", r));
const port = server.address().port;
const c = new PhoneCtlClient(`http://127.0.0.1:${port}`, "tok-js");

try {
  assert.equal((await c.health()).ok, true);
  assert.equal((await c.devices())[0].id, "d1");
  await c.tap("d1", 0.5, 0.25);
  await assert.rejects(() => c.device("nope"), (e) => e instanceof PhoneCtlError && e.status === 404 && e.detail === "unknown_device");
  const script = await c.runScript("android-1", "params.x * 2", { params: { x: 21 } });
  assert.equal(script.result, 42);
  const res = await c.chatRun(null, { template: "observe_all", devices: "all", dryRun: true, maxTokens: 500 });
  assert.deepEqual(res.events.map(e => e.type), ["assistant", "tool", "done"]);
  assert.equal(res.done.tokens_used, 9);
  assert.equal(res.done.devices[0], "d1");
  const chatReq = saw.find(s => s.url === "/api/chat");
  const chatBody = JSON.parse(chatReq.body);
  assert.equal(chatBody.template, "observe_all");
  assert.equal(chatBody.dry_run, true);
  assert.equal(chatBody.max_tokens, 500);
  assert.equal(chatReq.token, "tok-js");
  assert.equal(c.streamUrl("d1").endsWith("/devices/d1/stream?token=tok-js"), true);
  console.log("node sdk ok: health/devices/tap/error/runScript/chat SSE");
} finally {
  server.close();
}
