FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PHONECTL_VISION_HOST=0.0.0.0 \
    PHONECTL_VISION_PORT=8850 \
    PHONECTL_VISION_WARMUP=1 \
    PHONECTL_YOLO_MODEL=/models/yolox_tiny.onnx

WORKDIR /app

# OpenCV 运行时依赖（libGL/libglib）
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY services/vision/requirements.txt /app/services/vision/requirements.txt
RUN pip install -r /app/services/vision/requirements.txt

COPY services/__init__.py /app/services/__init__.py
COPY services/vision /app/services/vision
# 指标模块（phonectl/metrics.py，仅标准库 + fastapi；CPU/体积可忽略）
COPY phonectl/__init__.py /app/phonectl/__init__.py
COPY phonectl/metrics.py /app/phonectl/metrics.py
COPY phonectl/tls.py /app/phonectl/tls.py

# 下载 YOLOX-Tiny ONNX（SHA-256 校验）
RUN python -m services.vision.download_models --out /models/yolox_tiny.onnx

EXPOSE 8850

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8850/health', timeout=3).read()" || exit 1

CMD ["python", "-m", "services.vision.app"]
