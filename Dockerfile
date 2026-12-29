FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# OpenCV / 运行库
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY phonectl ./phonectl
COPY services ./services
COPY web ./web
COPY tools ./tools
COPY examples ./examples
COPY docs ./docs
COPY sdk ./sdk

# 安装 phone-ctl 及其依赖（fastapi/uvicorn/mcp/apscheduler/httpx/pillow/opencv/websockets/numpy）
RUN pip install --no-cache-dir ".[postgres]"

EXPOSE 8840 8841 8852 8853 8854 8855
CMD ["python", "-m", "phonectl", "serve"]
