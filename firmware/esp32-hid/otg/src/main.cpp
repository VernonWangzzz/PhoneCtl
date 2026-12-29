// ESP32-S3 OTG HID 固件主循环（骨架；协议/分发逻辑 host 已测，TinyUSB 后端待实现）。
#include <Arduino.h>

#include <string>

#include "../../common/hid_device.h"
#include "../../common/line_reader.h"
#include "otg_backend.h"

static OtgHidBackend backend;
static phonectl_hid::HidDevice device(backend, "0.1");
static phonectl_hid::LineReader reader(8192);

void setup() {
    Serial.begin(115200);
    backend.begin();
    Serial.println("{\"event\":\"boot\",\"firmware\":\"esp32-hid-otg\",\"version\":\"0.1\"}");
}

void loop() {
    while (Serial.available() > 0) {
        char c = static_cast<char>(Serial.read());
        std::string line;
        int rc = reader.feed(c, line);
        if (rc == 1) {
            std::string resp = device.handle_line(line);
            Serial.println(resp.c_str());
        } else if (rc == -1) {
            Serial.println(phonectl_hid::ack_error("line_too_long").c_str());
        }
    }
    delay(1);
}
