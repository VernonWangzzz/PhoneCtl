package io.phonectl;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;

public class TestSdk {
    private static String lastTapBody = "";
    private static String lastScriptBody = "";
    private static final AtomicInteger runPolls = new AtomicInteger();

    private static void send(HttpExchange ex, int status, String ctype, byte[] body) throws IOException {
        ex.getResponseHeaders().set("Content-Type", ctype);
        ex.sendResponseHeaders(status, body.length);
        try (OutputStream os = ex.getResponseBody()) { os.write(body); }
    }
    private static void json(HttpExchange ex, int status, String body) throws IOException {
        send(ex, status, "application/json", body.getBytes(StandardCharsets.UTF_8));
    }
    private static String readBody(HttpExchange ex) throws IOException {
        return new String(ex.getRequestBody().readAllBytes(), StandardCharsets.UTF_8);
    }

    public static void main(String[] args) throws Exception {
        if (args.length >= 2) { realSmoke(args[0], args[1]); return; }
        HttpServer srv = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        srv.createContext("/", ex -> {
            String path = ex.getRequestURI().getPath();
            String method = ex.getRequestMethod();
            try {
                if (ex.getRequestHeaders().getFirst("X-PhoneCtl-Token") == null) {
                    json(ex, 401, "{\"detail\":\"missing_or_bad_token\"}"); return;
                }
                if (path.equals("/health")) json(ex, 200, "{\"ok\":true,\"version\":\"0.1.0\"}");
                else if (path.equals("/devices")) json(ex, 200, "[{\"id\":\"dev1\",\"platform\":\"android\"}]");
                else if (path.equals("/devices/dev1/observe")) json(ex, 200, "{\"device_id\":\"dev1\",\"screen_text\":\"hi\",\"nodes\":[]}");
                else if (path.equals("/devices/dev1/screenshot")) send(ex, 200, "image/png", new byte[]{(byte)0x89,'P','N','G'});
                else if (path.equals("/devices/dev1/tap") && method.equals("POST")) { lastTapBody = readBody(ex); json(ex, 200, "{\"ok\":true}"); }
                else if (path.startsWith("/devices/bad/")) json(ex, 404, "{\"detail\":\"device_not_found\"}");
                else if (path.equals("/flows/demo/run")) json(ex, 200, "{\"run_id\":\"r1\",\"state\":\"running\"}");
                else if (path.equals("/runs/r1")) { int n = runPolls.incrementAndGet(); json(ex, 200, n == 1 ? "{\"run_id\":\"r1\",\"state\":\"running\"}" : "{\"run_id\":\"r1\",\"state\":\"finished\"}"); }
                else if (path.equals("/runs/r1/report.md")) send(ex, 200, "text/markdown", "# ok".getBytes(StandardCharsets.UTF_8));
                else if (path.equals("/groups")) json(ex, 200, "{\"groups\":[],\"aliases\":{}}");
                else if (path.equals("/agents")) json(ex, 200, "{\"agents\":[]}");
                else if (path.equals("/agents/a1/call")) { readBody(ex); json(ex, 200, "{\"result\":{\"x\":1,\"s\":\"中\"}}"); }
                else if (path.equals("/agents/a1/scripts/run")) { lastScriptBody = readBody(ex); json(ex, 200, "{\"ok\":true,\"state\":\"finished\"}"); }
                else if (path.equals("/ui-templates")) json(ex, 200, "{\"templates\":[{\"id\":\"t1\"}]}");
                else if (path.equals("/groups/g1/actions")) { readBody(ex); json(ex, 200, "{\"ok\":true,\"results\":[]}"); }
                else json(ex, 404, "{\"detail\":\"not_found\"}");
            } catch (Exception e) { json(ex, 500, "{\"detail\":\"" + e + "\"}"); }
        });
        srv.start();
        try {
            String base = "http://127.0.0.1:" + srv.getAddress().getPort();
            PhoneCtlClient c = new PhoneCtlClient(base, "t");
            Map<String, Object> health = (Map<String, Object>) c.health();
            check(Boolean.TRUE.equals(health.get("ok")), "health");
            List<?> devs = (List<?>) c.devices();
            check(devs.size() == 1 && ((Map<?, ?>) devs.get(0)).get("id").equals("dev1"), "devices");
            Map<String, Object> obs = (Map<String, Object>) c.observe("dev1");
            check("hi".equals(obs.get("screen_text")), "observe");
            byte[] png = c.screenshot("dev1");
            check(png.length >= 4 && (png[0] & 0xff) == 0x89, "screenshot bytes");
            c.tap("dev1", 0.5, 0.25, true);
            check(lastTapBody.replace(" ", "").equals("{\"x\":0.5,\"y\":0.25,\"norm\":true}"), "tap body " + lastTapBody);
            Map<String, Object> run = (Map<String, Object>) c.runFlow("demo", "dev1", Map.of("k", "v"));
            check("r1".equals(run.get("run_id")), "runFlow");
            Map<String, Object> waited = c.waitRun("r1", 3000, 50);
            check("finished".equals(waited.get("state")), "waitRun");
            check(String.valueOf(c.runReport("r1")).contains("# ok"), "report");
            Object groups = c.targets();
            check(groups instanceof Map, "groups");
            Map<String, Object> called = (Map<String, Object>) c.callAgent("a1", "file.list", Map.of("path", ""), 5);
            check(Long.valueOf(1).equals(called.get("x")) && "中".equals(called.get("s")), "callAgent unwrap");
            c.runScript("a1", "params.a*2", null, Map.of("a", 21), 5, false);
            check(lastScriptBody.contains("params.a*2") && lastScriptBody.contains("\"a\":21"), "runScript body");
            check(c.uiTemplates().size() == 1, "uiTemplates");
            c.groupAction("g1", List.of("dev1"), "tap", Map.of("x", 1), 10);
            // 错误路径
            boolean threw = false;
            try {
                c.tap("bad", 1, 2, false);
            } catch (PhoneCtlError e) {
                threw = e.status == 404 && String.valueOf(e.detail).contains("device_not_found");
            }
            check(threw, "PhoneCtlError 404 detail");
            // 无 token 时 401
            boolean noTok = false;
            try { new PhoneCtlClient(base, "").health(); } catch (PhoneCtlError e) { noTok = e.status == 401; }
            check(noTok, "401 without token");
            System.out.println("java sdk ok: health/devices/observe/screenshot/tap/runFlow/waitRun/report/agents/script/uiTemplates/error");
        } finally {
            srv.stop(0);
        }
    }

    @SuppressWarnings("unchecked")
    private static void realSmoke(String base, String token) {
        PhoneCtlClient c = new PhoneCtlClient(base, token);
        Map<String, Object> h = (Map<String, Object>) c.health();
        check(Boolean.TRUE.equals(h.get("ok")), "real health");
        List<?> devs = (List<?>) c.devices();
        Map<String, Object> g = (Map<String, Object>) c.targets();
        System.out.println("java sdk real ok: health=" + h.get("version") + " devices=" + devs.size() + " groups=" + g.keySet());
    }
    private static void check(boolean ok, String label) {
        if (!ok) throw new AssertionError("FAILED: " + label);
    }
}
