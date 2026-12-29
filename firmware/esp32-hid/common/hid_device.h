// 固件设备核心：串口 JSON 命令 → 校验 → 分发到 HID 后端（BLE/OTG 共用逻辑；host 可单测）。
#pragma once

#include <sstream>
#include <string>
#include <vector>

#include "hid_protocol.h"

namespace phonectl_hid {

class HidBackend {
public:
    virtual ~HidBackend() {}
    virtual const char* mode() const = 0;       // "ble" / "otg"
    virtual bool connected() const = 0;
    virtual bool tap(int x, int y) = 0;
    virtual bool swipe(int x1, int y1, int x2, int y2, int ms) = 0;
    virtual bool move(int dx, int dy) = 0;
    virtual bool click() = 0;
    virtual bool touch(const std::string& action, int x, int y) = 0;
    virtual bool key_system(const std::string& key) = 0;
    virtual bool key_char(const std::vector<std::string>& mods, const std::string& code) = 0;
    virtual bool text(const std::string& s) = 0;
    virtual bool clipboard(const std::string& s) = 0;
};

class HidDevice {
public:
    explicit HidDevice(HidBackend& backend, const char* version = "0.1")
        : backend_(backend), version_(version) {}

    std::string handle_line(const std::string& line) {
        HidCommand c;
        std::string err;
        if (!parse_hid_command(line, c, err)) return ack_error(err);
        if (!validate_hid_command(c, err)) return ack_error(err);
        if (c.cmd == "status") return status_json();
        if (c.cmd == "session") {
            if (c.has_op) session_active_ = (c.op == "start");
            return ack_ok();
        }
        if (c.cmd == "config") {
            if (c.has_screen_w) screen_w_ = static_cast<int>(c.screen_w);
            if (c.has_screen_h) screen_h_ = static_cast<int>(c.screen_h);
            if (c.has_rotation) rotation_ = static_cast<int>(c.rotation);
            if (c.has_pointer) pointer_ = c.pointer;
            if (c.has_click_settle_ms) click_settle_ms_ = static_cast<int>(c.click_settle_ms);
            return ack_ok();
        }
        if (c.cmd == "tap") return backend_.tap(static_cast<int>(c.x), static_cast<int>(c.y))
                                         ? ack_ok() : ack_error("backend_failed");
        if (c.cmd == "swipe") return backend_.swipe(static_cast<int>(c.x1), static_cast<int>(c.y1),
                                                    static_cast<int>(c.x2), static_cast<int>(c.y2),
                                                    static_cast<int>(c.ms))
                                         ? ack_ok() : ack_error("backend_failed");
        if (c.cmd == "move") return backend_.move(static_cast<int>(c.dx), static_cast<int>(c.dy))
                                         ? ack_ok() : ack_error("backend_failed");
        if (c.cmd == "click") return backend_.click() ? ack_ok() : ack_error("backend_failed");
        if (c.cmd == "touch") return backend_.touch(c.action, static_cast<int>(c.x), static_cast<int>(c.y))
                                         ? ack_ok() : ack_error("backend_failed");
        if (c.cmd == "key") {
            bool ok = c.has_code ? backend_.key_char(c.mods, c.code)
                                 : backend_.key_system(c.system_key);
            return ok ? ack_ok() : ack_error("backend_failed");
        }
        if (c.cmd == "text") return backend_.text(c.text) ? ack_ok() : ack_error("backend_failed");
        if (c.cmd == "clipboard") return backend_.clipboard(c.text) ? ack_ok() : ack_error("backend_failed");
        return ack_error("unknown_cmd: " + c.cmd);
    }

    int screen_w() const { return screen_w_; }
    int screen_h() const { return screen_h_; }
    int rotation() const { return rotation_; }
    const std::string& pointer() const { return pointer_; }
    int click_settle_ms() const { return click_settle_ms_; }
    bool session_active() const { return session_active_; }

private:
    HidBackend& backend_;
    std::string version_;
    int screen_w_ = 1170;
    int screen_h_ = 2532;
    int rotation_ = 0;
    std::string pointer_ = "relative";
    int click_settle_ms_ = 0;
    bool session_active_ = false;

    std::string status_json() const {
        std::ostringstream os;
        os << "{\"ok\":true,\"firmware\":\"esp32-hid\",\"version\":\"" << json_escape(version_)
           << "\",\"transport\":\"esp32\",\"mode\":\"" << json_escape(backend_.mode())
           << "\",\"pointer\":\"" << json_escape(pointer_)
           << "\",\"connected\":" << (backend_.connected() ? "true" : "false")
           << ",\"screen_w\":" << screen_w_ << ",\"screen_h\":" << screen_h_
           << ",\"rotation\":" << rotation_ << ",\"click_settle_ms\":" << click_settle_ms_
           << ",\"session\":" << (session_active_ ? "true" : "false") << "}";
        return os.str();
    }
};

}  // namespace phonectl_hid
