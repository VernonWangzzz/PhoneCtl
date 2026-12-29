#!/bin/bash
# 自建 LGPL 静态 ffmpeg（macOS）：只保留本仓库投屏需要的组件。
#
# 为什么自建：evermeet.cx 的 macOS 构建带 --enable-nonfree（faac）不可再分发；BtbN 没有 macOS 构建。
# 产出：<out-dir>/ffmpeg（LGPL-2.1+ 静态二进制约 3.5MB）+ <out-dir>/COPYING.LGPLv2.1
#
# 用法：
#   bash tools/build-ffmpeg-macos.sh                                  # 下载 7.1 源码并构建 arm64
#   bash tools/build-ffmpeg-macos.sh --src-archive ~/.cache/.../ffmpeg-7.1.tar.xz --out-dir third_party/bin/darwin-arm64
#   bash tools/build-ffmpeg-macos.sh --jobs 4
# 依赖：Xcode Command Line Tools（clang/make）、tar、curl。
# 版本与 configure 行记录在输出末尾，同时对应 packaging/desktop/bins.lock.json 的 ffmpeg 条目。
set -euo pipefail

FFMPEG_VERSION="7.1"
FFMPEG_URL="https://ffmpeg.org/releases/ffmpeg-${FFMPEG_VERSION}.tar.xz"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ARCH="$(uname -m)"
OUT_DIR="${ROOT}/third_party/bin/darwin-${ARCH}"
SRC_ARCHIVE=""
JOBS="$(sysctl -n hw.ncpu 2>/dev/null || echo 4)"

while [ $# -gt 0 ]; do
  case "$1" in
    --src-archive) SRC_ARCHIVE="${2:-}"; shift 2 ;;
    --out-dir) OUT_DIR="${2:-}"; shift 2 ;;
    --jobs) JOBS="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "✘ 未知参数: $1" >&2; exit 2 ;;
  esac
done

if [ "$(uname -s)" != "Darwin" ]; then
  echo "✘ 本脚本只适用于 macOS（当前 $(uname -s)）" >&2
  exit 2
fi

WORK="$(mktemp -d "${TMPDIR:-/tmp}/phonectl-ffmpeg.XXXXXX")"
cleanup() { rm -rf "$WORK"; }
trap cleanup EXIT

if [ -z "$SRC_ARCHIVE" ]; then
  SRC_ARCHIVE="${WORK}/ffmpeg-${FFMPEG_VERSION}.tar.xz"
  echo "== 下载 ${FFMPEG_URL}"
  curl -fL --max-time 300 -o "$SRC_ARCHIVE" "$FFMPEG_URL"
fi
[ -f "$SRC_ARCHIVE" ] || { echo "✘ 找不到源码包: ${SRC_ARCHIVE}" >&2; exit 1; }
echo "== 源码: ${SRC_ARCHIVE} sha256=$(shasum -a 256 "$SRC_ARCHIVE" | awk '{print $1}')"

tar -xf "$SRC_ARCHIVE" -C "$WORK"
SRC_DIR="${WORK}/ffmpeg-${FFMPEG_VERSION}"
[ -d "$SRC_DIR" ] || { echo "✘ 解压后找不到 ${SRC_DIR}" >&2; exit 1; }

CONFIGURE_FLAGS=(
  --disable-gpl --disable-nonfree --disable-everything --disable-doc --disable-network --disable-autodetect
  --enable-demuxer=h264 --enable-parser=h264 --enable-decoder=h264
  --enable-encoder=mjpeg --enable-muxer=mjpeg --enable-muxer=image2pipe
  --enable-protocol=pipe --enable-filter=scale,format --enable-swscale
  --enable-static --disable-shared
)
if [ "$ARCH" = "x86_64" ]; then
  CONFIGURE_FLAGS+=(--disable-x86asm)
fi

cd "$SRC_DIR"
echo "== configure: ./configure ${CONFIGURE_FLAGS[*]}"
./configure "${CONFIGURE_FLAGS[@]}" >"${WORK}/configure.log" 2>&1 || { tail -20 "${WORK}/configure.log" >&2; exit 1; }
grep -E "^License:" "${WORK}/configure.log" || true
echo "== make -j${JOBS} ffmpeg"
make -j"${JOBS}" ffmpeg >"${WORK}/make.log" 2>&1 || { tail -30 "${WORK}/make.log" >&2; exit 1; }

mkdir -p "$OUT_DIR"
cp -f ffmpeg "${OUT_DIR}/ffmpeg"
chmod 755 "${OUT_DIR}/ffmpeg"
cp -f COPYING.LGPLv2.1 "${OUT_DIR}/COPYING.LGPLv2.1"
echo "✔ 内置 ffmpeg: ${OUT_DIR}/ffmpeg ($(wc -c < "${OUT_DIR}/ffmpeg" | tr -d ' ') 字节) sha256=$(shasum -a 256 "${OUT_DIR}/ffmpeg" | awk '{print $1}')"
echo "  ffmpeg ${FFMPEG_VERSION} 源码: ${FFMPEG_URL}"
echo "  configure: ${CONFIGURE_FLAGS[*]}"
"${OUT_DIR}/ffmpeg" -hide_banner -encoders 2>/dev/null | grep -q mjpeg || { echo "✘ 产物缺 mjpeg 编码器" >&2; exit 1; }
"${OUT_DIR}/ffmpeg" -hide_banner -decoders 2>/dev/null | grep -q h264 || { echo "✘ 产物缺 h264 解码器" >&2; exit 1; }
echo "✔ 自检通过（mjpeg 编码器 + h264 解码器）"
