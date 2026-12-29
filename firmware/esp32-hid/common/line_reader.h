// 串口行缓冲：按 \r / \n 切分 JSON-line，处理 \r\n、空行与超长行（无 Arduino 依赖，host 可测）。
#pragma once

#include <cstddef>
#include <string>

namespace phonectl_hid {

class LineReader {
public:
    explicit LineReader(size_t max_len = 8192) : max_(max_len) {}

    // 返回 1=一行完成（写入 out，不含换行）；0=继续；-1=该行超长被丢弃。
    int feed(char c, std::string& out) {
        out.clear();
        if (c == '\n' && last_was_cr_) {
            last_was_cr_ = false;
            return 0;
        }
        last_was_cr_ = (c == '\r');
        if (c == '\r' || c == '\n') {
            if (overflow_) {
                overflow_ = false;
                buf_.clear();
                return -1;
            }
            if (buf_.empty()) return 0;
            out.swap(buf_);
            buf_.clear();
            return 1;
        }
        if (buf_.size() >= max_) {
            overflow_ = true;
            buf_.clear();
            return 0;
        }
        buf_.push_back(c);
        return 0;
    }

    bool overflowed() const { return overflow_; }
    void clear() {
        buf_.clear();
        overflow_ = false;
        last_was_cr_ = false;
    }

private:
    size_t max_;
    std::string buf_;
    bool overflow_ = false;
    bool last_was_cr_ = false;
};

}  // namespace phonectl_hid
