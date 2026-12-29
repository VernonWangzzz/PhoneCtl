// Host-side unit test for firmware/esp32-hid/common/hid_protocol.h (no hardware needed).
#include <cassert>
#include <iostream>
#include <string>

#include "../common/hid_protocol.h"

using namespace phonectl_hid;

static void check_ok(const std::string& line, const std::string& cmd) {
    HidCommand c;
    std::string err;
    bool ok = parse_hid_command(line, c, err);
    if (!ok) {
        std::cerr << "parse failed: " << line << " err=" << err << "\n";
        std::exit(1);
    }
    if (c.cmd != cmd) {
        std::cerr << "cmd mismatch: " << c.cmd << " != " << cmd << "\n";
        std::exit(1);
    }
    if (!validate_hid_command(c, err)) {
        std::cerr << "validate failed: " << line << " err=" << err << "\n";
        std::exit(1);
    }
}

static void check_parse_fail(const std::string& line) {
    HidCommand c;
    std::string err;
    if (parse_hid_command(line, c, err)) {
        std::cerr << "expected parse failure: " << line << "\n";
        std::exit(1);
    }
}

int main() {
    check_ok("{\"cmd\":\"status\"}", "status");
    check_ok("{\"cmd\":\"session\",\"op\":\"start\"}", "session");
    check_ok("{\"cmd\":\"config\",\"screen_w\":1170,\"screen_h\":2532,\"rotation\":90,"
             "\"pointer\":\"absolute\",\"click_settle_ms\":25}", "config");
    check_ok("{\"cmd\":\"tap\",\"x\":100,\"y\":200,\"ms\":0}", "tap");
    check_ok("{\"cmd\":\"swipe\",\"x1\":1,\"y1\":2,\"x2\":3,\"y2\":4,\"ms\":250}", "swipe");
    check_ok("{\"cmd\":\"move\",\"dx\":-20,\"dy\":30}", "move");
    check_ok("{\"cmd\":\"click\"}", "click");
    check_ok("{\"cmd\":\"touch\",\"action\":\"down\",\"x\":5,\"y\":6}", "touch");
    check_ok("{\"cmd\":\"key\",\"system\":\"home\"}", "key");
    check_ok("{\"cmd\":\"key\",\"mods\":[\"gui\",\"shift\"],\"code\":\"v\"}", "key");
    check_ok("{\"cmd\":\"text\",\"text\":\"hello\"}", "text");
    check_ok("{\"cmd\":\"text\",\"text\":\"\\u4f60\\u597d\\n世界\\\"\\\\\"}", "text");
    check_ok("{\"cmd\":\"clipboard\",\"op\":\"paste\",\"text\":\"你好\"}", "clipboard");
    check_ok("{\"cmd\":\"status\",\"future\":{\"nested\":[1,2,3]}}", "status");

    HidCommand c;
    std::string err;
    assert(parse_hid_command("{\"cmd\":\"tap\",\"x\":100,\"y\":200}", c, err));
    assert(c.has_x && c.x == 100 && c.has_y && c.y == 200);
    assert(parse_hid_command("{\"cmd\":\"text\",\"text\":\"\\u4f60\\u597d\\n世界\\\"\\\\\"}", c, err));
    assert(c.text == "你好\n世界\"\\");
    assert(parse_hid_command("{\"cmd\":\"key\",\"mods\":[\"gui\",\"shift\"],\"code\":\"v\"}", c, err));
    assert(c.mods.size() == 2 && c.mods[0] == "gui" && c.mods[1] == "shift" && c.code == "v");

    // validation failures
    const char* bad_cmds[] = {
        "{\"cmd\":\"tap\",\"x\":10}",
        "{\"cmd\":\"swipe\",\"x1\":1,\"y1\":2,\"x2\":3}",
        "{\"cmd\":\"move\",\"dx\":1}",
        "{\"cmd\":\"touch\",\"action\":\"wat\",\"x\":1,\"y\":2}",
        "{\"cmd\":\"config\",\"screen_w\":0}",
        "{\"cmd\":\"config\",\"rotation\":45}",
        "{\"cmd\":\"config\",\"pointer\":\"wat\"}",
        "{\"cmd\":\"config\",\"click_settle_ms\":-1}",
        "{\"cmd\":\"key\",\"mods\":[\"gui\"]}",
        "{\"cmd\":\"wat\"}",
    };
    for (const char* line : bad_cmds) {
        HidCommand bc;
        if (!parse_hid_command(line, bc, err)) {
            std::cerr << "should parse but invalid: " << line << " err=" << err << "\n";
            std::exit(1);
        }
        if (validate_hid_command(bc, err)) {
            std::cerr << "expected validate failure: " << line << "\n";
            std::exit(1);
        }
    }
    check_parse_fail("{not-json}");
    check_parse_fail("{\"cmd\":\"tap\",\"x\":\"oops\"}");
    check_parse_fail("{\"cmd\":\"tap\",\"x\":1,}");
    check_parse_fail("{\"cmd\":\"status\"} trailing");

    assert(json_escape("a\"b\\c\n") == "a\\\"b\\\\c\\n");
    assert(ack_ok() == "{\"ok\":true}");
    assert(ack_error("bad") == "{\"ok\":false,\"error\":\"bad\"}");
    std::cout << "hid_protocol host tests ok\n";
    return 0;
}
