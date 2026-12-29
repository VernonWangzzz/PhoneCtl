// ESP32-S3 HID 固件共享协议：JSON-line 解析/校验（无第三方依赖，host 可编译单测）。
// 协议见 firmware/esp32-hid/README.md 与 docs/ios-hid.md。
#pragma once

#include <cctype>
#include <cstdlib>
#include <sstream>
#include <string>
#include <vector>

namespace phonectl_hid {

struct HidCommand {
    std::string cmd;
    std::string pointer;
    std::string action;
    std::string op;
    std::string system_key;
    std::string code;
    std::string text;
    std::vector<std::string> mods;

    long x = 0, y = 0;
    long dx = 0, dy = 0;
    long x1 = 0, y1 = 0, x2 = 0, y2 = 0, ms = 0;
    long screen_w = 0, screen_h = 0, rotation = 0, click_settle_ms = 0;

    bool has_x = false, has_y = false;
    bool has_dx = false, has_dy = false;
    bool has_x1 = false, has_y1 = false, has_x2 = false, has_y2 = false, has_ms = false;
    bool has_screen_w = false, has_screen_h = false, has_rotation = false;
    bool has_click_settle_ms = false;
    bool has_pointer = false, has_action = false, has_op = false;
    bool has_system = false, has_code = false, has_text = false, has_mods = false;
};

class Parser {
public:
    explicit Parser(const std::string& s) : s_(s), i_(0) {}

    bool parse(HidCommand& out, std::string& err) {
        skip_ws();
        if (!expect('{')) return fail(err, "not_object");
        skip_ws();
        if (peek() == '}') {
            ++i_;
        } else {
            while (true) {
                std::string key;
                if (!parse_string(key, err)) return false;
                skip_ws();
                if (!expect(':')) return fail(err, "expected_colon");
                skip_ws();
                if (!parse_field(key, out, err)) return false;
                skip_ws();
                if (peek() == ',') {
                    ++i_;
                    skip_ws();
                    continue;
                }
                if (expect('}')) break;
                return fail(err, "expected_comma_or_brace");
            }
        }
        skip_ws();
        if (i_ != s_.size()) return fail(err, "trailing_data");
        return true;
    }

private:
    const std::string& s_;
    size_t i_;

    char peek() const { return i_ < s_.size() ? s_[i_] : '\0'; }

    void skip_ws() {
        while (i_ < s_.size() && std::isspace(static_cast<unsigned char>(s_[i_]))) ++i_;
    }

    bool expect(char c) {
        if (i_ < s_.size() && s_[i_] == c) {
            ++i_;
            return true;
        }
        return false;
    }

    static bool fail(std::string& err, const char* msg) {
        err = msg;
        return false;
    }

    static void append_utf8(std::string& out, unsigned cp) {
        if (cp <= 0x7F) {
            out.push_back(static_cast<char>(cp));
        } else if (cp <= 0x7FF) {
            out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else {
            out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        }
    }

    bool parse_string(std::string& out, std::string& err) {
        out.clear();
        if (!expect('"')) return fail(err, "expected_string");
        while (i_ < s_.size()) {
            char c = s_[i_++];
            if (c == '"') return true;
            if (static_cast<unsigned char>(c) < 0x20) return fail(err, "bad_string_control");
            if (c != '\\') {
                out.push_back(c);
                continue;
            }
            if (i_ >= s_.size()) return fail(err, "bad_escape");
            char e = s_[i_++];
            switch (e) {
                case '"': out.push_back('"'); break;
                case '\\': out.push_back('\\'); break;
                case '/': out.push_back('/'); break;
                case 'b': out.push_back('\b'); break;
                case 'f': out.push_back('\f'); break;
                case 'n': out.push_back('\n'); break;
                case 'r': out.push_back('\r'); break;
                case 't': out.push_back('\t'); break;
                case 'u': {
                    if (i_ + 4 > s_.size()) return fail(err, "bad_unicode");
                    unsigned cp = 0;
                    for (int k = 0; k < 4; ++k) {
                        char h = s_[i_++];
                        cp <<= 4;
                        if (h >= '0' && h <= '9') cp |= static_cast<unsigned>(h - '0');
                        else if (h >= 'a' && h <= 'f') cp |= static_cast<unsigned>(h - 'a' + 10);
                        else if (h >= 'A' && h <= 'F') cp |= static_cast<unsigned>(h - 'A' + 10);
                        else return fail(err, "bad_unicode");
                    }
                    append_utf8(out, cp);
                    break;
                }
                default: return fail(err, "bad_escape");
            }
        }
        return fail(err, "unterminated_string");
    }

    bool parse_int(long& out, std::string& err) {
        size_t start = i_;
        if (peek() == '-') ++i_;
        size_t digits = 0;
        while (i_ < s_.size() && std::isdigit(static_cast<unsigned char>(s_[i_]))) {
            ++i_;
            ++digits;
        }
        if (digits == 0) return fail(err, "expected_int");
        try {
            out = std::stol(s_.substr(start, i_ - start));
        } catch (...) {
            return fail(err, "int_range");
        }
        return true;
    }

    bool parse_mods(std::vector<std::string>& out, std::string& err) {
        out.clear();
        if (!expect('[')) return fail(err, "expected_array");
        skip_ws();
        if (expect(']')) return true;
        while (true) {
            std::string item;
            if (!parse_string(item, err)) return false;
            out.push_back(item);
            skip_ws();
            if (peek() == ',') {
                ++i_;
                skip_ws();
                continue;
            }
            if (expect(']')) return true;
            return fail(err, "expected_comma_or_bracket");
        }
    }

    static bool is_int_key(const std::string& k) {
        return k == "x" || k == "y" || k == "dx" || k == "dy" || k == "x1" || k == "y1" ||
               k == "x2" || k == "y2" || k == "ms" || k == "screen_w" || k == "screen_h" ||
               k == "rotation" || k == "click_settle_ms";
    }

    static bool is_str_key(const std::string& k) {
        return k == "cmd" || k == "pointer" || k == "action" || k == "op" || k == "system" ||
               k == "code" || k == "text" || k == "mods";
    }

    bool parse_field(const std::string& key, HidCommand& out, std::string& err) {
        char c = peek();
        if (c == '"') {
            if (is_int_key(key) || key == "mods") return fail(err, "type_mismatch");
            std::string val;
            if (!parse_string(val, err)) return false;
            if (key == "cmd") out.cmd = val;
            else if (key == "pointer") { out.pointer = val; out.has_pointer = true; }
            else if (key == "action") { out.action = val; out.has_action = true; }
            else if (key == "op") { out.op = val; out.has_op = true; }
            else if (key == "system") { out.system_key = val; out.has_system = true; }
            else if (key == "code") { out.code = val; out.has_code = true; }
            else if (key == "text") { out.text = val; out.has_text = true; }
            return true;
        }
        if (c == '-' || std::isdigit(static_cast<unsigned char>(c))) {
            if (is_str_key(key)) return fail(err, "type_mismatch");
            long val = 0;
            if (!parse_int(val, err)) return false;
            if (key == "x") { out.x = val; out.has_x = true; }
            else if (key == "y") { out.y = val; out.has_y = true; }
            else if (key == "dx") { out.dx = val; out.has_dx = true; }
            else if (key == "dy") { out.dy = val; out.has_dy = true; }
            else if (key == "x1") { out.x1 = val; out.has_x1 = true; }
            else if (key == "y1") { out.y1 = val; out.has_y1 = true; }
            else if (key == "x2") { out.x2 = val; out.has_x2 = true; }
            else if (key == "y2") { out.y2 = val; out.has_y2 = true; }
            else if (key == "ms") { out.ms = val; out.has_ms = true; }
            else if (key == "screen_w") { out.screen_w = val; out.has_screen_w = true; }
            else if (key == "screen_h") { out.screen_h = val; out.has_screen_h = true; }
            else if (key == "rotation") { out.rotation = val; out.has_rotation = true; }
            else if (key == "click_settle_ms") { out.click_settle_ms = val; out.has_click_settle_ms = true; }
            return true;
        }
        if (c == '[') {
            if (key != "mods" && is_str_key(key)) return fail(err, "type_mismatch");
            if (key == "mods") {
                if (!parse_mods(out.mods, err)) return false;
                out.has_mods = true;
                return true;
            }
            return skip_value(err);
        }
        if (c == 't' || c == 'f' || c == 'n') {
            if (s_.compare(i_, 4, "true") == 0) { i_ += 4; return true; }
            if (s_.compare(i_, 5, "false") == 0) { i_ += 5; return true; }
            if (s_.compare(i_, 4, "null") == 0) { i_ += 4; return true; }
            return fail(err, "bad_literal");
        }
        if (c == '{') return skip_value(err);
        return fail(err, "expected_value");
    }

    bool skip_value(std::string& err) {
        int depth = 0;
        bool in_str = false;
        bool esc = false;
        while (i_ < s_.size()) {
            char c = s_[i_++];
            if (in_str) {
                if (esc) esc = false;
                else if (c == '\\') esc = true;
                else if (c == '"') in_str = false;
                continue;
            }
            if (c == '"') in_str = true;
            else if (c == '{' || c == '[') ++depth;
            else if (c == '}' || c == ']') {
                if (--depth == 0) return true;
            }
        }
        return fail(err, "unterminated_value");
    }
};

inline bool parse_hid_command(const std::string& line, HidCommand& out, std::string& err) {
    out = HidCommand();
    Parser p(line);
    return p.parse(out, err);
}

inline bool validate_hid_command(const HidCommand& c, std::string& err) {
    if (c.cmd.empty()) { err = "missing_cmd"; return false; }
    if (c.cmd != "status" && c.cmd != "session" && c.cmd != "config" && c.cmd != "tap" &&
        c.cmd != "swipe" && c.cmd != "touch" && c.cmd != "move" && c.cmd != "click" &&
        c.cmd != "key" && c.cmd != "text" && c.cmd != "clipboard") {
        err = "unknown_cmd: " + c.cmd;
        return false;
    }
    if (c.cmd == "config") {
        if (c.has_screen_w && c.screen_w <= 0) { err = "bad_screen_w"; return false; }
        if (c.has_screen_h && c.screen_h <= 0) { err = "bad_screen_h"; return false; }
        if (c.has_rotation && c.rotation != 0 && c.rotation != 90 && c.rotation != 180 &&
            c.rotation != 270) { err = "bad_rotation"; return false; }
        if (c.has_pointer && c.pointer != "relative" && c.pointer != "absolute") {
            err = "bad_pointer"; return false;
        }
        if (c.has_click_settle_ms && c.click_settle_ms < 0) {
            err = "bad_click_settle_ms"; return false;
        }
        return true;
    }
    if (c.cmd == "tap") {
        if (!c.has_x || !c.has_y) { err = "missing_x_y"; return false; }
        return true;
    }
    if (c.cmd == "swipe") {
        if (!c.has_x1 || !c.has_y1 || !c.has_x2 || !c.has_y2) { err = "missing_swipe_coords"; return false; }
        return true;
    }
    if (c.cmd == "move") {
        if (!c.has_dx || !c.has_dy) { err = "missing_dx_dy"; return false; }
        return true;
    }
    if (c.cmd == "touch") {
        if (c.action != "down" && c.action != "move" && c.action != "up") {
            err = "unknown_touch_action: " + c.action; return false;
        }
        if (!c.has_x || !c.has_y) { err = "missing_x_y"; return false; }
        return true;
    }
    if (c.cmd == "key") {
        if (!c.has_system && !c.has_code) { err = "key_requires_system_or_code"; return false; }
        return true;
    }
    if (c.cmd == "text" || c.cmd == "clipboard") {
        if (!c.has_text) { err = "missing_text"; return false; }
        return true;
    }
    if (c.cmd == "session") {
        if (c.has_op && c.op != "start" && c.op != "stop") { err = "bad_session_op"; return false; }
        return true;
    }
    return true;
}

inline std::string json_escape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (unsigned char c : s) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            default:
                if (c < 0x20) {
                    static const char* hex = "0123456789abcdef";
                    out += "\\u00";
                    out.push_back(hex[(c >> 4) & 0xF]);
                    out.push_back(hex[c & 0xF]);
                } else {
                    out.push_back(static_cast<char>(c));
                }
        }
    }
    return out;
}

inline std::string ack_ok() { return "{\"ok\":true}"; }
inline std::string ack_error(const std::string& msg) {
    return "{\"ok\":false,\"error\":\"" + json_escape(msg) + "\"}";
}

}  // namespace phonectl_hid
