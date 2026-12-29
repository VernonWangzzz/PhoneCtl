"""主机侧 JS 运行时（Node 桥）：在电脑上跑 JS 驱动本机连接的 iOS/Android/PC 设备。

与设备端 Android Rhino 桥（`phonectl js` 下发到 Agent）互补：
- 设备端 JS：脚本在手机里跑，只能用于 Android Agent；
- 主机侧 JS（本模块）：脚本在电脑上（Node）跑，通过 `phonectl` 的驱动/感知链操作任何本机驱动已连接的设备
  （iOS WDA / Android adb / PC / Web），不需要 Agent，也不依赖设备端 Rhino。

实现：`runtime/js/host_bridge.js` 用 Node `vm` 执行脚本，通过 stdin/stdout 同步 JSON-line RPC 回调 Python
（`HostJsRunner._handle` 调 `AppState`）。API 子集（与 Agent JS 同名同语义，坐标归一化 0..1）：
`console.log / sleep / tap / swipe / longTap / text / press / launch / screenshot / screenText /
find / waitFor / click / clickText / waitText / ocr / ocrText / params`。

限制（如实）：
- 需要本机有 Node.js（`PHONECTL_NODE` 可指定路径）；不是 Rhino，脚本里可用 Node 全局但上下文只暴露白名单对象（无 require/process/fs）。
- 有超时（`--timeout`，默认 60s）：超时 Python 直接杀 node 进程（脚本里的阻塞循环也能终止），但已发出的设备操作不会回滚。
- `clickText/waitText` 只基于无障碍树文本（精确优先、其次包含），不走 OCR 兜底；`ocr()` 另行调用控制面 Vision（macOS 才可用，失败抛错）。
- 单选设备（一个 device_id）；`currentPackage/clipboard/open_url` 等依赖驱动方法，不支持时明确 `not_supported`；
- `ocr()` 有独立超时（`PHONECTL_HOST_JS_OCR_TIMEOUT`，默认 2s），超时返回 `ocr_timeout`（本机 macOS Vision E5RT 异常时不拖死整脚本）；
- 主机侧无悬浮窗/文件操作 API；与 Android 端不完全等价（见 `runtime/js/compat_aliases.js` 与文档）。
"""
from __future__ import annotations

import base64
import json
import os
import re
import select
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any


class HostJsError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def node_binary() -> str | None:
    p = os.environ.get("PHONECTL_NODE", "").strip()
    if p:
        return p if (Path(p).is_file() or shutil.which(p)) else None
    return shutil.which("node")


def bridge_path() -> Path:
    return Path(__file__).resolve().parents[1] / "runtime" / "js" / "host_bridge.js"


def _match_selector(nodes: Any, sel: Any) -> dict[str, Any] | None:
    if not isinstance(sel, dict):
        raise HostJsError("bad_selector", "选择器需为对象")
    for n in nodes or []:
        if not isinstance(n, dict):
            continue
        label = str(n.get("label") or "")
        value = str(n.get("value") or "")
        name = str(n.get("name") or "")
        typ = str(n.get("type") or "")
        joined = " ".join(x for x in (label, value, name) if x)
        if sel.get("text") not in (None, "") and sel["text"] not in (label, value):
            continue
        tc = sel.get("textContains") or sel.get("contains") or sel.get("text_contains")
        if tc and str(tc) not in joined:
            continue
        tm = sel.get("textMatches") or sel.get("regex") or sel.get("text_matches")
        if tm:
            try:
                if not re.search(str(tm), joined):
                    continue
            except re.error:
                continue
        desc = sel.get("desc") or sel.get("descContains")
        if desc and str(desc) not in label and str(desc) not in value:
            continue
        sid = sel.get("id")
        if sid and str(sid) not in name:
            continue
        cls = sel.get("className") or sel.get("class")
        if cls and typ.split(".")[-1] != str(cls):
            continue
        skip = False
        for bkey in ("clickable", "enabled", "visible"):
            if sel.get(bkey) is not None and bool(n.get(bkey, True)) != bool(sel[bkey]):
                skip = True
                break
        if skip:
            continue
        ex = sel.get("excludeText") or sel.get("exclude_text")
        if ex and str(ex) in joined:
            continue
        return dict(n)
    return None


class HostJsRunner:
    def __init__(self, state: Any, device_id: str, *, timeout: float = 60.0, node: str | None = None):
        self.state = state
        self.device_id = device_id
        self.timeout = max(0.2, float(timeout))
        self.node = node or node_binary()

    # ---- RPC 处理（JS 调 Python） ----
    def _handle(self, method: str, params: dict[str, Any]) -> Any:
        st = self.state
        dev = self.device_id
        if method == "sleep":
            ms = float(params.get("ms") or 0)
            time.sleep(max(0.0, min(ms, 60000.0)) / 1000.0)
            return True
        if method == "observe":
            obs = st.observe(dev)
            return {"screen_text": obs.screen_text, "width": obs.width, "height": obs.height,
                    "nodes": list(obs.nodes)}
        if method == "screen_size":
            obs = st.observe(dev)
            return {"width": obs.width, "height": obs.height}
        if method == "screen_text":
            return st.observe(dev).screen_text
        if method == "tap":
            st.tap_xy(dev, float(params["x"]), float(params["y"]), norm=True)
            return True
        if method == "swipe":
            st.swipe(dev, float(params["x1"]), float(params["y1"]), float(params["x2"]),
                     float(params["y2"]), duration_ms=int(params.get("duration_ms", 300)), norm=True)
            return True
        if method == "type_text":
            st.type_text(dev, str(params.get("text", "")))
            return True
        if method == "press":
            st.driver(dev).press(dev, str(params.get("key", "")))
            return True
        if method == "launch":
            st.driver(dev).launch(dev, str(params.get("bundle", "")))
            return True
        if method == "screenshot":
            return base64.b64encode(st.screenshot(dev)).decode("ascii")
        if method == "find":
            sel = params.get("selector")
            sel_obj = sel if isinstance(sel, dict) else json.loads(sel or "{}")
            timeout_ms = float(params.get("timeoutMs") or 0)
            deadline = time.monotonic() + max(0.0, min(timeout_ms, 60000.0)) / 1000.0
            while True:
                obs = st.observe(dev)
                hit = _match_selector(obs.nodes, sel_obj)
                if hit is not None:
                    return hit
                if time.monotonic() >= deadline:
                    return None
                time.sleep(0.25)
        if method == "click":
            hit = self._handle("find", {"selector": params.get("selector"),
                                        "timeoutMs": params.get("timeoutMs", 3000)})
            if not hit:
                return False
            obs = st.observe(dev)
            rect = hit.get("rect") or [0, 0, 0, 0]
            cx = (float(rect[0]) + float(rect[2]) / 2.0) / float(obs.width)
            cy = (float(rect[1]) + float(rect[3]) / 2.0) / float(obs.height)
            st.tap_xy(dev, cx, cy, norm=True)
            return True
        if method == "click_text":
            target = str(params.get("text", ""))
            raw_tmo = params.get("timeoutMs")
            timeout_ms = float(raw_tmo) if raw_tmo is not None else 6000.0
            deadline = time.monotonic() + max(0.0, min(timeout_ms, 60000.0)) / 1000.0
            while True:
                obs = st.observe(dev)
                hit = _match_selector(obs.nodes, {"text": target}) or _match_selector(obs.nodes, {"textContains": target})
                if hit is not None:
                    rect = hit.get("rect") or [0, 0, 0, 0]
                    cx = (float(rect[0]) + float(rect[2]) / 2.0) / float(obs.width)
                    cy = (float(rect[1]) + float(rect[3]) / 2.0) / float(obs.height)
                    st.tap_xy(dev, cx, cy, norm=True)
                    return True
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.25)
        if method == "wait_text":
            timeout = min(float(params.get("timeoutMs") or 6000) / 1000.0, 60.0)
            return bool(st.wait_text(dev, str(params.get("text", "")), timeout=max(0.0, timeout)))
        if method == "current_package":
            drv = st.driver(dev)
            fn = getattr(drv, "current_package", None)
            if not callable(fn):
                raise HostJsError("not_supported", "当前驱动不支持 current_package")
            return str(fn(dev))
        if method in ("clipboard_get", "clipboard_set", "open_url"):
            drv = st.driver(dev)
            attr = {"clipboard_get": "get_clipboard", "clipboard_set": "set_clipboard",
                    "open_url": "open_url"}[method]
            fn = getattr(drv, attr, None)
            if not callable(fn):
                raise HostJsError("not_supported", f"当前驱动不支持 {attr}")
            if method == "clipboard_get":
                return str(fn(dev))
            if method == "clipboard_set":
                fn(dev, str(params.get("text", "")))
                return True
            fn(dev, str(params.get("url", "")))
            return True
        if method in ("find_color", "find_multi_color", "find_image"):
            from phonectl import image_ops

            png = st.screenshot(dev)
            try:
                if method == "find_color":
                    return image_ops.find_color(png, str(params.get("color", "")),
                                                int(params.get("tolerance", 12)), params.get("roi"))
                if method == "find_multi_color":
                    return image_ops.find_multi_color(png, params.get("colors") or [],
                                                      int(params.get("tolerance", 12)), params.get("roi"))
                return image_ops.find_template(png, str(params.get("templateB64", "")),
                                               float(params.get("threshold", 0.8)), params.get("roi"))
            except ValueError as exc:
                raise HostJsError("bad_params", str(exc)) from exc
        if method == "ocr":
            import queue as _queue
            import threading as _threading

            from phonectl.perceive.ocr import recognize

            png = st.screenshot(dev)
            lang = str(params.get("lang") or "").strip()
            langs = tuple(x.strip() for x in lang.split(",") if x.strip()) if lang else ("zh-Hans", "en-US")
            try:
                _ocr_tmo = max(0.2, float(os.environ.get("PHONECTL_HOST_JS_OCR_TIMEOUT", "2")))
            except ValueError:
                _ocr_tmo = 2.0

            def _work() -> None:
                try:
                    _q.put(("ok", recognize(png, langs or ("zh-Hans", "en-US"))))
                except Exception as exc:  # noqa: BLE001
                    _q.put(("err", exc))

            _q: _queue.Queue = _queue.Queue(maxsize=1)
            _t = _threading.Thread(target=_work, daemon=True, name="host-js-ocr")
            _t.start()
            try:
                _kind, _val = _q.get(timeout=_ocr_tmo)
            except _queue.Empty as exc:
                raise HostJsError("ocr_timeout", f"OCR 超过 {_ocr_tmo:g}s 未返回") from exc
            if _kind == "err":
                raise _val
            blocks = _val
            out = []
            for b in blocks:
                bbox = b["bbox"].model_dump() if hasattr(b["bbox"], "model_dump") else dict(b["bbox"])
                out.append({"text": b["text"], "confidence": round(float(b["confidence"]), 4), "bbox": bbox})
            return out
        raise HostJsError("unsupported_method", f"主机 JS 不支持方法: {method}")

    # ---- 执行脚本 ----
    def run(self, source: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.node or not (Path(self.node).is_file() or shutil.which(self.node)):
            raise HostJsError("node_not_found", "未找到 node（请安装 Node.js 或设置 PHONECTL_NODE）")
        bridge = bridge_path()
        if not bridge.is_file():
            raise HostJsError("bridge_missing", f"缺少 bridge 脚本: {bridge}")
        with tempfile.TemporaryDirectory(prefix="phonectl-js-") as td:
            script_path = Path(td) / "main.js"
            script_path.write_text(source, encoding="utf-8")
            cmd = [self.node, str(bridge), str(script_path)]
            if params:
                cmd += ["--params", json.dumps(params, ensure_ascii=False)]
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, bufsize=0)
            logs: list[str] = []
            rpcs = 0
            result: Any = None
            error: str | None = None
            ok = False
            t0 = time.monotonic()
            deadline = t0 + self.timeout
            buf = b""
            eof = False
            try:
                while True:
                    # 从原始字节缓冲按 \n 切行（select + 文本流的内部缓冲会丢行：log 与 rpc 同块到达时死等）
                    if b"\n" in buf:
                        raw_line, buf = buf.split(b"\n", 1)
                        line = raw_line.decode("utf-8", "replace").rstrip("\r")
                    elif eof:
                        if buf:
                            raw_line, buf = buf, b""
                            line = raw_line.decode("utf-8", "replace").rstrip("\r")
                        else:
                            rc = proc.wait(timeout=1)
                            if error is None and not ok:
                                err_txt = ""
                                try:
                                    err_txt = (proc.stderr.read() or b"").decode("utf-8", "replace").strip() if proc.stderr else ""
                                except Exception:  # noqa: BLE001
                                    err_txt = ""
                                error = f"node 进程异常退出(rc={rc})" + (f": {err_txt[:300]}" if err_txt else "")
                            break
                    else:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            error = f"timeout: 脚本超过 {self.timeout:g}s 未结束"
                            proc.kill()
                            break
                        ready, _, _ = select.select([proc.stdout], [], [], remaining)
                        if not ready:
                            continue
                        chunk = os.read(proc.stdout.fileno(), 65536)
                        if not chunk:
                            eof = True
                        else:
                            buf += chunk
                        continue
                    if time.monotonic() > deadline and error is None and not ok:
                        error = f"timeout: 脚本超过 {self.timeout:g}s 未结束"
                        proc.kill()
                        break
                    if not line.strip():
                        continue
                    try:
                        msg = json.loads(line)
                    except Exception:  # noqa: BLE001
                        continue
                    typ = msg.get("type")
                    if typ == "log":
                        logs.append(str(msg.get("line", "")))
                    elif typ == "rpc":
                        rpcs += 1
                        try:
                            data = self._handle(str(msg.get("method")), msg.get("params") or {})
                            reply = {"type": "rpc_result", "id": msg.get("id"), "ok": True, "result": data}
                        except HostJsError as exc:
                            reply = {"type": "rpc_result", "id": msg.get("id"), "ok": False,
                                     "error": f"{exc.code}: {exc.message}"}
                        except Exception as exc:  # noqa: BLE001
                            reply = {"type": "rpc_result", "id": msg.get("id"), "ok": False,
                                     "error": f"{type(exc).__name__}: {exc}"}
                        try:
                            assert proc.stdin is not None
                            proc.stdin.write((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
                            proc.stdin.flush()
                        except Exception as exc:  # noqa: BLE001
                            error = f"回写 RPC 失败: {type(exc).__name__}: {exc}"
                            proc.kill()
                            break
                    elif typ == "done":
                        ok = bool(msg.get("ok"))
                        result = msg.get("result")
                        error = msg.get("error")
                        break
            finally:
                if proc.poll() is None:
                    try:
                        if proc.stdin:
                            proc.stdin.close()
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        proc.wait(timeout=1)
                    except Exception:  # noqa: BLE001
                        proc.kill()
                        try:
                            proc.wait(timeout=1)
                        except Exception:  # noqa: BLE001
                            pass
            return {"ok": ok, "result": result, "error": error, "logs": logs, "rpcs": rpcs,
                    "duration_ms": int((time.monotonic() - t0) * 1000)}
