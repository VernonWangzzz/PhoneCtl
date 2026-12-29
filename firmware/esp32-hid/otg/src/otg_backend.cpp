// 骨架实现：全部返回 false（真实 TinyUSB HID 发送层待硬件到货）。
// TODO(硬件到货): TinyUSB HID composite (mouse/keyboard/绝对指针) + 指针相对/绝对映射。
#include "otg_backend.h"

void OtgHidBackend::begin() {}
bool OtgHidBackend::tap(int, int) { return false; }
bool OtgHidBackend::swipe(int, int, int, int, int) { return false; }
bool OtgHidBackend::move(int, int) { return false; }
bool OtgHidBackend::click() { return false; }
bool OtgHidBackend::touch(const std::string&, int, int) { return false; }
bool OtgHidBackend::key_system(const std::string&) { return false; }
bool OtgHidBackend::key_char(const std::vector<std::string>&, const std::string&) { return false; }
bool OtgHidBackend::text(const std::string&) { return false; }
bool OtgHidBackend::clipboard(const std::string&) { return false; }
