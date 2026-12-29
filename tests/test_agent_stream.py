from __future__ import annotations

from phonectl.agents import stream
from phonectl.agents.stream import H264JpegDecoder


def test_agent_decoder_ffmpeg_args_are_midstream_safe():
    # 32 字节 probesize 在从 GOP 中间接入 raw H264 时会错位（Invalid pts / 只解出几帧）
    args = stream.AGENT_FFMPEG_IN_ARGS
    assert "-probesize" in args and args[args.index("-probesize") + 1] == "4096"
    assert "0" == args[args.index("-analyzeduration") + 1]
    assert "1" == args[args.index("-threads") + 1]
    out = stream.AGENT_FFMPEG_OUT_ARGS
    assert out[out.index("-fps_mode") + 1] == "passthrough"
    assert "mjpeg" in out


def test_decoder_handles_missing_ffmpeg_fail_closed():
    dec = H264JpegDecoder(ffmpeg="/nonexistent/phonectl-ffmpeg")
    assert dec.error and "ffmpeg" in dec.error
    dec.feed(b"\x00\x00\x00\x01\x67")  # 不应抛异常
    assert dec.fresh() is None
    dec.close()  # 幂等，不抛异常
