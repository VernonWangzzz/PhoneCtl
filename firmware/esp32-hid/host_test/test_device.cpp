// Host-side test for firmware/esp32-hid/common/hid_device.h (fake HID backend, no hardware).
#include <iostream>
#include <string>
#include <vector>

#include "../common/hid_device.h"
#include "../common/line_reader.h"

using namespace phonectl_hid;

struct FakeBackend : public HidBackend {
    const char* mode() const override { return "otg"; }
    bool connected() const override { return connected_; }
    bool connected_ = true;
    bool fail = false;
    std::vector<std::string> calls;

    bool tap(int x, int y) override {
        calls.push_back("tap:" + std::to_string(x) + "," + std::to_string(y));
        return !fail;
    }
    bool swipe(int x1, int y1, int x2, int y2, int ms) override {
        calls.push_back("swipe:" + std::to_string(x1) + "," + std::to_string(y1) + "," +
                        std::to_string(x2) + "," + std::to_string(y2) + "," + std::to_string(ms));
        return !fail;
    }
    bool move(int dx, int dy) override {
        calls.push_back("move:" + std::to_string(dx) + "," + std::to_string(dy));
        return !fail;
    }
    bool click() override { calls.push_back("click"); return !fail; }
    bool touch(const std::string& action, int x, int y) override {
        calls.push_back("touch:" + action + ":" + std::to_string(x) + "," + std::to_string(y));
        return !fail;
    }
    bool key_system(const std::string& key) override {
        calls.push_back("key_system:" + key);
        return !fail;
    }
    bool key_char(const std::vector<std::string>& mods, const std::string& code) override {
        std::string m;
        for (size_t i = 0; i < mods.size(); ++i) m += (i ? "," : "") + mods[i];
        calls.push_back("key_char:" + m + ":" + code);
        return !fail;
    }
    bool text(const std::string& s) override {
        calls.push_back("text:" + s);
        return !fail;
    }
    bool clipboard(const std::string& s) override {
        calls.push_back("clipboard:" + s);
        return !fail;
    }
};

static bool contains(const std::string& s, const std::string& sub) {
    return s.find(sub) != std::string::npos;
}

int main() {
    FakeBackend fb;
    HidDevice dev(fb, "0.1");
    auto h = [&](const std::string& line) { return dev.handle_line(line); };

    std::string st = h("{\"cmd\":\"status\"}");
    if (!contains(st, "\"ok\":true") || !contains(st, "\"mode\":\"otg\"") ||
        !contains(st, "\"pointer\":\"relative\"") || !contains(st, "\"connected\":true") ||
        !contains(st, "\"screen_w\":1170") || !contains(st, "\"screen_h\":2532") ||
        !contains(st, "\"firmware\":\"esp32-hid\"")) {
        std::cerr << "bad status: " << st << "\n";
        return 1;
    }
    if (h("{\"cmd\":\"session\",\"op\":\"start\"}") != "{\"ok\":true}" ||
        !dev.session_active()) {
        std::cerr << "session start failed\n";
        return 1;
    }
    if (h("{\"cmd\":\"config\",\"screen_w\":1000,\"screen_h\":2000,\"rotation\":90,"
          "\"pointer\":\"absolute\",\"click_settle_ms\":25}") != "{\"ok\":true}" ||
        dev.screen_w() != 1000 || dev.screen_h() != 2000 || dev.rotation() != 90 ||
        dev.pointer() != "absolute" || dev.click_settle_ms() != 25) {
        std::cerr << "config state mismatch\n";
        return 1;
    }
    if (h("{\"cmd\":\"tap\",\"x\":10,\"y\":20}") != "{\"ok\":true}") return 1;
    if (h("{\"cmd\":\"swipe\",\"x1\":1,\"y1\":2,\"x2\":3,\"y2\":4,\"ms\":250}") != "{\"ok\":true}") return 1;
    if (h("{\"cmd\":\"move\",\"dx\":-5,\"dy\":7}") != "{\"ok\":true}") return 1;
    if (h("{\"cmd\":\"click\"}") != "{\"ok\":true}") return 1;
    if (h("{\"cmd\":\"touch\",\"action\":\"down\",\"x\":5,\"y\":6}") != "{\"ok\":true}") return 1;
    if (h("{\"cmd\":\"key\",\"system\":\"home\"}") != "{\"ok\":true}") return 1;
    if (h("{\"cmd\":\"key\",\"mods\":[\"gui\"],\"code\":\"v\"}") != "{\"ok\":true}") return 1;
    if (h("{\"cmd\":\"text\",\"text\":\"hello\"}") != "{\"ok\":true}") return 1;
    if (h("{\"cmd\":\"clipboard\",\"op\":\"paste\",\"text\":\"你好\"}") != "{\"ok\":true}") return 1;

    const std::vector<std::string> expect = {
        "tap:10,20", "swipe:1,2,3,4,250", "move:-5,7", "click", "touch:down:5,6",
        "key_system:home", "key_char:gui:v", "text:hello", "clipboard:你好"};
    if (fb.calls != expect) {
        std::cerr << "calls mismatch; got:";
        for (const auto& c : fb.calls) std::cerr << " [" << c << "]";
        std::cerr << "\n";
        return 1;
    }
    // 无效命令/校验失败：不调用 backend，返回错误 JSON
    if (h("{\"cmd\":\"tap\",\"x\":\"oops\",\"y\":1}") != "{\"ok\":false,\"error\":\"type_mismatch\"}") {
        std::cerr << "bad tap type mismatch\n";
        return 1;
    }
    if (!contains(h("{\"cmd\":\"wat\"}"), "\"ok\":false")) return 1;
    if (!contains(h("{\"cmd\":\"config\",\"rotation\":45}"), "bad_rotation")) return 1;
    // backend 失败
    fb.fail = true;
    if (h("{\"cmd\":\"tap\",\"x\":1,\"y\":2}") != "{\"ok\":false,\"error\":\"backend_failed\"}") {
        std::cerr << "backend failure not propagated\n";
        return 1;
    }
    // connected 状态可反映在 status
    fb.fail = false;
    fb.connected_ = false;
    if (!contains(h("{\"cmd\":\"status\"}"), "\"connected\":false")) return 1;

    // LineReader：分片、CRLF、空行、超长行
    {
        LineReader r(64);
        std::string line, out;
        const std::string input = "{\"cmd\":\"status\"}\r\n\n{\"cmd\":\"tap\",\"x\":1,\"y\":2}\r";
        int lines = 0, overflow = 0;
        for (char ch : input) {
            int rc = r.feed(ch, out);
            if (rc == 1) {
                ++lines;
                if (lines == 1 && out != "{\"cmd\":\"status\"}") return 1;
                if (lines == 2 && out != "{\"cmd\":\"tap\",\"x\":1,\"y\":2}") return 1;
            } else if (rc == -1) {
                ++overflow;
            }
        }
        if (lines != 2 || overflow != 0) {
            std::cerr << "line reader basic failed lines=" << lines << " overflow=" << overflow << "\n";
            return 1;
        }
        LineReader tiny(4);
        const std::string longline = "abcdefgh\nok\n";
        lines = 0; overflow = 0;
        for (char ch : longline) {
            int rc = tiny.feed(ch, out);
            if (rc == 1) ++lines;
            else if (rc == -1) ++overflow;
        }
        if (overflow != 1 || lines != 1 || out != "ok") {
            std::cerr << "line reader overflow failed overflow=" << overflow << " lines=" << lines << "\n";
            return 1;
        }
    }

    std::cout << "hid_device host tests ok\n";
    return 0;
}
