package io.phonectl;

/** 非 2xx 响应错误（含 HTTP 状态码与服务端 detail）。 */
public class PhoneCtlError extends RuntimeException {
    public final int status;
    public final Object detail;

    public PhoneCtlError(int status, Object detail) {
        super("phone-ctl HTTP " + status + ": " + detail);
        this.status = status;
        this.detail = detail;
    }
}
