// 骨架实现：全部返回 false（host 协议/分发可测，真实 BLE 发送层待硬件到货）。
// TODO(ESP32-S3 到货): NimBLE HID over GATT + 绝对/相对指针 + 键盘/文本输入。
#include "ble_backend.h"

void BleHidBackend::begin() {}
bool BleHidBackend::tap(int, int) { return false; }
bool BleHidBackend::swipe(int, int, int, int, int) { return false; }
bool BleHidBackend::move(int, int) { return false; }
bool BleHidBackend::click() { return false; }
bool BleHidBackend::touch(const std::string&, int, int) { return false; }
bool BleHidBackend::key_system(const std::string&) { return false; }
bool BleHidBackend::key_char(const std::vector<std::string>&, const std::string&) { return false; }
bool BleHidBackend::text(const std::string&) { return false; }
bool BleHidBackend::clipboard(const std::string&) { return false; }
