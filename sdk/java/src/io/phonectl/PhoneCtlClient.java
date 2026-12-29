package io.phonectl;

import java.io.IOException;
import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** phone-ctl 控制面 Java SDK（JDK 17+，零第三方依赖）。 */
public class PhoneCtlClient {
    private final String baseUrl;
    private final String token;
    private final Duration timeout;
    private final HttpClient http;

    public PhoneCtlClient(String baseUrl, String token) {
        this(baseUrl, token, Duration.ofSeconds(30));
    }

    public PhoneCtlClient(String baseUrl, String token, Duration timeout) {
        this.baseUrl = (baseUrl == null ? "http://127.0.0.1:8840" : baseUrl).replaceAll("/+$", "");
        this.token = token == null ? "" : token;
        this.timeout = timeout == null ? Duration.ofSeconds(30) : timeout;
        this.http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(10)).build();
    }

    public static String enc(String s) {
        return URLEncoder.encode(String.valueOf(s), StandardCharsets.UTF_8).replace("+", "%20");
    }

    private Object request(String method, String path, Object body, Map<String, String> params,
                           boolean raw, Duration overrideTimeout) {
        StringBuilder url = new StringBuilder(baseUrl).append(path);
        if (params != null && !params.isEmpty()) {
            char sep = path.contains("?") ? '&' : '?';
            for (Map.Entry<String, String> e : params.entrySet()) {
                if (e.getValue() == null) continue;
                url.append(sep).append(enc(e.getKey())).append('=').append(enc(e.getValue()));
                sep = '&';
            }
        }
        HttpRequest.Builder b = HttpRequest.newBuilder(URI.create(url.toString()))
                .timeout(overrideTimeout == null ? timeout : overrideTimeout);
        if (!token.isEmpty()) b.header("X-PhoneCtl-Token", token);
        if (body != null) {
            b.header("Content-Type", "application/json");
            b.method(method, HttpRequest.BodyPublishers.ofString(Json.stringify(body), StandardCharsets.UTF_8));
        } else {
            b.method(method, HttpRequest.BodyPublishers.noBody());
        }
        try {
            HttpResponse<byte[]> resp = http.send(b.build(), HttpResponse.BodyHandlers.ofByteArray());
            byte[] bytes = resp.body() == null ? new byte[0] : resp.body();
            String text = new String(bytes, StandardCharsets.UTF_8);
            if (resp.statusCode() < 200 || resp.statusCode() >= 300) {
                Object detail = text;
                try {
                    Object parsed = Json.parse(text);
                    if (parsed instanceof Map && ((Map<?, ?>) parsed).containsKey("detail")) {
                        detail = ((Map<?, ?>) parsed).get("detail");
                    }
                } catch (Exception ignored) {}
                throw new PhoneCtlError(resp.statusCode(), detail);
            }
            if (raw) return bytes;
            String ctype = resp.headers().firstValue("content-type").orElse("");
            if (ctype.contains("application/json")) {
                return text.isEmpty() ? null : Json.parse(text);
            }
            // JSON 无 content-type 的场景也尝试解析；纯文本按字符串返回
            if (text.startsWith("{") || text.startsWith("[")) {
                try { return Json.parse(text); } catch (Exception ignored) {}
            }
            return text;
        } catch (IOException e) {
            throw new RuntimeException("phone-ctl request failed: " + e.getMessage(), e);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new RuntimeException("phone-ctl request interrupted", e);
        }
    }

    private Object get(String path) { return request("GET", path, null, null, false, null); }
    private Object post(String path, Object body) { return request("POST", path, body, null, false, null); }

    public Object health() { return get("/health"); }
    public Object devices() { return get("/devices"); }
    public Object device(String id) { return get("/devices/" + enc(id)); }
    public Object observe(String id) { return get("/devices/" + enc(id) + "/observe"); }
    public byte[] screenshot(String id) { return (byte[]) request("GET", "/devices/" + enc(id) + "/screenshot", null, null, true, null); }
    public Object tap(String id, double x, double y, boolean norm) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("x", x); body.put("y", y); body.put("norm", norm);
        return post("/devices/" + enc(id) + "/tap", body);
    }
    public Object swipe(String id, double x1, double y1, double x2, double y2, int durationMs, boolean norm) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("x1", x1); body.put("y1", y1); body.put("x2", x2); body.put("y2", y2);
        body.put("duration_ms", durationMs); body.put("norm", norm);
        return post("/devices/" + enc(id) + "/swipe", body);
    }
    public Object tapText(String id, String target, String by) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("target", target); body.put("by", by == null ? "auto" : by);
        return post("/devices/" + enc(id) + "/tap-text", body);
    }
    public Object typeText(String id, String text) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("text", text);
        return post("/devices/" + enc(id) + "/type", body);
    }

    public Object runFlow(String name, String deviceId, Map<String, Object> vars) {
        Map<String, Object> body = new LinkedHashMap<>();
        if (deviceId != null && !deviceId.isEmpty()) body.put("device_id", deviceId);
        if (vars != null) body.put("vars", vars);
        return post("/flows/" + enc(name) + "/run", body);
    }
    public Object runStatus(String runId) { return get("/runs/" + enc(runId)); }
    public String runReport(String runId) { return String.valueOf(get("/runs/" + enc(runId) + "/report.md")); }

    @SuppressWarnings("unchecked")
    public Map<String, Object> waitRun(String runId, long timeoutMs, long intervalMs) {
        long deadline = System.currentTimeMillis() + timeoutMs;
        while (true) {
            Object st = runStatus(runId);
            Map<String, Object> m = st instanceof Map ? (Map<String, Object>) st : new LinkedHashMap<>();
            if (!"running".equals(String.valueOf(m.get("state"))) || System.currentTimeMillis() >= deadline) return m;
            try { Thread.sleep(intervalMs); } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                return m;
            }
        }
    }

    public Object targets() { return get("/groups"); }
    public Object setAlias(String id, String alias) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("alias", alias);
        return request("PUT", "/devices/" + enc(id) + "/alias", body, null, false, null);
    }
    public Object saveGroup(String name, List<String> deviceIds, boolean append) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("device_ids", deviceIds == null ? new ArrayList<>() : deviceIds);
        body.put("append", append);
        return request("PUT", "/groups/" + enc(name), body, null, false, null);
    }
    public Object deleteGroup(String name) { return request("DELETE", "/groups/" + enc(name), null, null, false, null); }

    public Object groupAction(String group, List<String> deviceIds, String action, Map<String, Object> params, int jitterMs) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("device_ids", deviceIds == null ? new ArrayList<>() : deviceIds);
        body.put("action", action);
        body.put("params", params == null ? new LinkedHashMap<>() : params);
        body.put("jitter_ms", jitterMs);
        return post("/groups/" + enc(group) + "/actions", body);
    }

    public Object groupScript(String group, String source, String scriptId, Map<String, Object> params,
                              List<String> deviceIds, int waitS, boolean encrypt, int maxWorkers) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("device_ids", deviceIds == null ? new ArrayList<>() : deviceIds);
        body.put("wait_s", waitS); body.put("encrypt", encrypt); body.put("max_workers", maxWorkers);
        if (source != null) body.put("source", source);
        if (scriptId != null) body.put("script_id", scriptId);
        if (params != null) body.put("params", params);
        return request("POST", "/groups/" + enc(group) + "/scripts/run", body, null, false, Duration.ofSeconds(waitS + 15L));
    }

    public Object agents() { return get("/agents"); }

    @SuppressWarnings("unchecked")
    public Object callAgent(String agentId, String method, Map<String, Object> params, int timeoutSec) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("method", method);
        body.put("params", params == null ? new LinkedHashMap<>() : params);
        body.put("timeout", timeoutSec);
        Object r = request("POST", "/agents/" + enc(agentId) + "/call", body, null, false, Duration.ofSeconds(timeoutSec + 5L));
        if (r instanceof Map && ((Map<?, ?>) r).containsKey("result")) return ((Map<String, Object>) r).get("result");
        return r;
    }

    public Object runScript(String agentId, String source, String scriptId, Map<String, Object> params,
                            int waitS, boolean encrypt) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("wait_s", waitS); body.put("encrypt", encrypt);
        if (source != null) body.put("source", source);
        if (scriptId != null) body.put("script_id", scriptId);
        if (params != null) body.put("params", params);
        return request("POST", "/agents/" + enc(agentId) + "/scripts/run", body, null, false, Duration.ofSeconds(waitS + 15L));
    }

    @SuppressWarnings("unchecked")
    public List<Object> uiTemplates() {
        Object r = get("/ui-templates");
        if (r instanceof Map && ((Map<?, ?>) r).get("templates") instanceof List) {
            return (List<Object>) ((Map<?, ?>) r).get("templates");
        }
        return new ArrayList<>();
    }
    public Object saveUiTemplate(Map<String, Object> t) { return post("/ui-templates", t); }
    public Object deleteUiTemplate(String id) { return request("DELETE", "/ui-templates/" + enc(id), null, null, false, null); }
}
