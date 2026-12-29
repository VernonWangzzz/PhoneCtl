// phone-ctl TypeScript/JavaScript SDK (M22). ESM, no runtime deps (Node 18+ fetch).
// 用法:
//   import { PhoneCtlClient } from "./phonectl.mjs";
//   const c = new PhoneCtlClient("http://127.0.0.1:8840", "token");
//   console.log(await c.health());
//   for await (const ev of c.chat("观察当前屏幕", { dryRun: true })) console.log(ev);

export class PhoneCtlError extends Error {
  constructor(status, detail) {
    super(`phone-ctl HTTP ${status}: ${typeof detail === "string" ? detail : JSON.stringify(detail)}`);
    this.name = "PhoneCtlError";
    this.status = status;
    this.detail = detail;
  }
}

export class PhoneCtlClient {
  constructor(baseUrl = "http://127.0.0.1:8840", token = "", opts = {}) {
    this.baseUrl = baseUrl.replace(/\/+$/, "");
    this.token = token;
    this.timeoutMs = opts.timeoutMs ?? 30000;
  }

  headers(extra = {}) {
    return this.token ? { "X-PhoneCtl-Token": this.token, ...extra } : { ...extra };
  }

  streamUrl(deviceId) {
    return `${this.baseUrl}/devices/${deviceId}/stream${this.token ? `?token=${encodeURIComponent(this.token)}` : ""}`;
  }

  async request(method, path, { json, params, raw = false, timeoutMs } = {}) {
    const url = new URL(this.baseUrl + path);
    if (params) for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && v !== null) url.searchParams.set(k, String(v));
    }
    const init = { method, headers: this.headers(json !== undefined ? { "Content-Type": "application/json" } : {}), signal: AbortSignal.timeout(timeoutMs ?? this.timeoutMs) };
    if (json !== undefined) init.body = JSON.stringify(json);
    const resp = await fetch(url, init);
    if (!resp.ok) {
      let detail = await resp.text();
      try { detail = JSON.parse(detail).detail ?? detail; } catch (_) {}
      throw new PhoneCtlError(resp.status, detail);
    }
    if (raw) return new Uint8Array(await resp.arrayBuffer());
    const ctype = resp.headers.get("content-type") || "";
    return ctype.startsWith("application/json") ? resp.json() : resp.text();
  }

  health() { return this.request("GET", "/health"); }
  devices() { return this.request("GET", "/devices"); }
  device(id) { return this.request("GET", `/devices/${id}`); }
  observe(id) { return this.request("GET", `/devices/${id}/observe`); }
  screenshot(id) { return this.request("GET", `/devices/${id}/screenshot`, { raw: true }); }
  tap(id, x, y, norm = true) { return this.request("POST", `/devices/${id}/tap`, { json: { x, y, norm } }); }
  swipe(id, x1, y1, x2, y2, durationMs = 300, norm = true) {
    return this.request("POST", `/devices/${id}/swipe`, { json: { x1, y1, x2, y2, duration_ms: durationMs, norm } });
  }
  tapText(id, target, by = "auto") { return this.request("POST", `/devices/${id}/tap-text`, { json: { target, by } }); }
  typeText(id, text) { return this.request("POST", `/devices/${id}/type`, { json: { text } }); }

  runFlow(name, deviceId, vars = {}) {
    const body = { vars };
    if (deviceId) body.device_id = deviceId;
    return this.request("POST", `/flows/${name}/run`, { json: body });
  }
  runStatus(runId) { return this.request("GET", `/runs/${runId}`); }
  runReport(runId) { return this.request("GET", `/runs/${runId}/report.md`); }
  async waitRun(runId, timeoutMs = 60000, intervalMs = 500) {
    const deadline = Date.now() + timeoutMs;
    while (true) {
      const st = await this.runStatus(runId);
      if (st.state !== "running" || Date.now() >= deadline) return st;
      await new Promise(r => setTimeout(r, intervalMs));
    }
  }

  targets() { return this.request("GET", "/groups"); }
  setAlias(id, alias) { return this.request("PUT", `/devices/${id}/alias`, { json: { alias } }); }
  saveGroup(name, deviceIds, append = false) {
    return this.request("PUT", `/groups/${encodeURIComponent(name)}`, { json: { device_ids: deviceIds, append } });
  }
  deleteGroup(name) { return this.request("DELETE", `/groups/${encodeURIComponent(name)}`); }

  groupAction(group, deviceIds, action, params = {}, jitterMs = 300) {
    return this.request("POST", `/groups/${encodeURIComponent(group)}/actions`,
      { json: { device_ids: deviceIds, action, params, jitter_ms: jitterMs } });
  }
  groupScript(group, { source, scriptId, params, deviceIds = [], waitS = 10, encrypt = false, maxWorkers = 4 } = {}) {
    const body = { device_ids: deviceIds, wait_s: waitS, encrypt, max_workers: maxWorkers };
    if (source !== undefined) body.source = source;
    if (scriptId !== undefined) body.script_id = scriptId;
    if (params !== undefined) body.params = params;
    return this.request("POST", `/groups/${encodeURIComponent(group)}/scripts/run`, { json: body, timeoutMs: waitS * 1000 + 15000 });
  }

  agents() { return this.request("GET", "/agents"); }
  callAgent(agentId, method, params = {}, timeout = 30) {
    return this.request("POST", `/agents/${agentId}/call`, { json: { method, params, timeout }, timeoutMs: timeout * 1000 + 5000 })
      .then(r => (r && typeof r === "object" && "result" in r ? r.result : r));
  }
  runScript(agentId, source, { scriptId, params, waitS = 10, encrypt = false } = {}) {
    const body = { wait_s: waitS, encrypt };
    if (source !== undefined) body.source = source;
    if (scriptId !== undefined) body.script_id = scriptId;
    if (params !== undefined) body.params = params;
    return this.request("POST", `/agents/${agentId}/scripts/run`, { json: body, timeoutMs: waitS * 1000 + 15000 });
  }

  uiTemplates() { return this.request("GET", "/ui-templates").then(r => r.templates || []); }
  saveUiTemplate(t) { return this.request("POST", "/ui-templates", { json: t }); }
  deleteUiTemplate(id) { return this.request("DELETE", `/ui-templates/${id}`); }

  // 流式 SSE：yield 每个事件对象
  async *chat(goal, { template, deviceId, devices, dryRun = false, maxSteps = 12, maxDevices = 8, maxTokens = 0, timeoutMs = 180000 } = {}) {
    const body = { dry_run: dryRun, max_steps: maxSteps, max_devices: maxDevices, max_tokens: maxTokens };
    if (goal !== undefined && goal !== null) body.goal = goal;
    if (template) body.template = template;
    if (deviceId) body.device_id = deviceId;
    if (devices !== undefined) body.devices = devices;
    const resp = await fetch(this.baseUrl + "/api/chat", {
      method: "POST", headers: this.headers({ "Content-Type": "application/json" }),
      body: JSON.stringify(body), signal: AbortSignal.timeout(timeoutMs),
    });
    if (!resp.ok) {
      let detail = await resp.text();
      try { detail = JSON.parse(detail).detail ?? detail; } catch (_) {}
      throw new PhoneCtlError(resp.status, detail);
    }
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let idx;
      while ((idx = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, idx).trim();
        buf = buf.slice(idx + 1);
        if (!line.startsWith("data:")) continue;
        const payload = line.slice(5).trim();
        if (!payload) continue;
        try { yield JSON.parse(payload); } catch (_) {}
      }
    }
  }

  async chatRun(goal, opts = {}) {
    const events = [];
    for await (const ev of this.chat(goal, opts)) events.push(ev);
    const done = [...events].reverse().find(e => e.type === "done") || {};
    return { events, done };
  }
}
