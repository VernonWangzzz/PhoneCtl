// 骨架：OTG HID 后端未实现（等 ESP32-S3 + 支持数据传输的 USB 线/转接器到货）。
#pragma once

#include "../../common/hid_device.h"

class OtgHidBackend : public phonectl_hid::HidBackend {
public:
    void begin();
    const char* mode() const override { return "otg"; }
    bool connected() const override { return false; }
    bool tap(int x, int y) override;
    bool swipe(int x1, int y1, int x2, int y2, int ms) override;
    bool move(int dx, int dy) override;
    bool click() override;
    bool touch(const std::string& action, int x, int y) override;
    bool key_system(const std::string& key) override;
    bool key_char(const std::vector<std::string>& mods, const std::string& code) override;
    bool text(const std::string& s) override;
    bool clipboard(const std::string& s) override;
};
