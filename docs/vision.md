# 视觉服务

统一 HTTP 视觉服务，独立于控制面运行（默认 `127.0.0.1:8850`，`PHONECTL_VISION_HOST/PORT`）。

## 安装与启动

```bash
cd ~/phone-ctl
.venv/bin/pip install rapidocr onnxruntime     # RapidOCR 3.10.1 + ONNX Runtime 1.32.0（Python 3.13）
.venv/bin/python -m services.vision.app        # 监听 127.0.0.1:8850
```

RapidOCR 包自带默认 PP-OCR 检测/方向/识别 ONNX 模型（本机安装的 3.10.1 默认模型为 `PP-OCRv6_det_small` / `PP-OCRv6_rec_small` + `ch_ppocr_mobile_v2.0_cls`，位于 venv `rapidocr/models/`）；比计划里的 PP-OCRv5 更新，接口与后处理一致。

## 端点

- `GET /health` → `{ok, ocr:{engine,available}, detect:{engine,available}, find_image, find_color}`
- `POST /vision/ocr {image_b64, roi?: [x,y,w,h], lang?}` → `{ok, engine, blocks:[{text, box:[[x,y]...], confidence, bbox:{x,y,w,h}}], count, width, height, took_ms}`；ROI 下 `box/bbox` 坐标已偏移回整图（像素）
- `POST /vision/find_image {image_b64, template_b64, threshold?=0.8, scales?=[0.8,0.9,1.0,1.1,1.25], roi?}` → `{found, score, x, y, w, h, nx, ny, scale, took_ms}`；OpenCV `TM_CCOEFF_NORMED` 多尺度；灰度方差 `<2.0` 的纯色/近似纯色模板直接拒绝（HTTP 400）
- `POST /vision/find_color {image_b64, color? | colors?: [{dx,dy,color,tolerance?}], tolerance?=12, roi?}` → 单点 `{found,x,y,nx,ny,color,tolerance,took_ms}` / 多点（首点锚点）`{found,x,y,nx,ny,color,points,tolerance,checked,took_ms}`；`nx/ny` 为命中点中心归一化 0..1
- `POST /vision/detect {image_b64, threshold?=0.3}` → `{ok, engine:"yolox-onnx", model, objects:[{label, class_id, score, box:[x1,y1,x2,y2], x,y,w,h,nx,ny}], count, took_ms, input_hw, took_ms_wall}`；YOLOX ONNX（Apache-2.0，COCO 80 类）letterbox 114 + 网格解码 + 逐类 NMS(0.45)；模型路径取 `PHONECTL_YOLO_MODEL`（未配置/文件缺失 503 fail-closed）

## 检测模型（YOLOX ONNX）

```bash
.venv/bin/python -m services.vision.download_models
# → ~/.cache/phonectl/yolox_tiny.onnx（20,219,662 字节，sha256 427cc366…0b0f7 校验）
PHONECTL_YOLO_MODEL=~/.cache/phonectl/yolox_tiny.onnx .venv/bin/python -m services.vision.app
```

- 模型来源：Megvii YOLOX 官方 release `yolox_tiny.onnx`（输入 [1,3,416,416] float32 0..255，输出 [1,3549,85] 未解码 `cx,cy,w,h,obj,*80cls`）；实现 `services/vision/yolo_onnx.py`（`letterbox` / `decode_yolox` / `YoloxOnnxDetector`），不依赖 Ultralytics（避开 AGPL）。
- 实测（2026-12-22）：
  - 测试图 dog.jpg（768×576，非仓库文件）：冷启动 wall 123ms / detect 43ms；热态 wall 40ms / detect 31ms；对象 `bicycle 0.8871 box[124,130,561,419]`、`car 0.7034`、`cat 0.5757`、`dog 0.5194`、`truck 0.5058`（tiny 模型，自行车框准确；dog 置信度偏低）
  - 真机截图（1080×2340 Agent UI）：detect 16ms，未检出 COCO 目标（expected，界面无宠物/车辆）
  - 单元：`decode_yolox` 合成网格（stride 8/32）、`letterbox` ratio/灰边、503 fail-closed、FakeDetector 端点；带 env 时真实模型测试通过

## Docker 部署

```bash
docker build -f services/vision/Dockerfile -t phonectl-vision:0.3.0 .
docker run --rm -d --name phonectl-vision -p 8850:8850 phonectl-vision:0.3.0
# 容器内已安装 rapidocr 3.10.1（自带默认 ONNX 模型）并在构建时下载校验 YOLOX-Tiny → /models/yolox_tiny.onnx
```

- `services/vision/Dockerfile`（python:3.13-slim + libgl1/libglib2.0-0 + requirements.txt + download_models + HEALTHCHECK `/health`），`.dockerignore` 排除 `.venv/.git/agents/android/build` 等；镜像 `phonectl-vision:0.3.0` 约 980MB（可后续精简）。
- 实测（colima aarch64 Docker，端口映射 8851→8850）：
  - `/health` → `ocr.available=true`、`detect.available=true`、`model=/models/yolox_tiny.onnx`
  - `/vision/ocr` 生成图：首次 3455ms（模型加载）、二次 1366ms，文本完全正确 `设置 蓝牙 NFC 无线局域网 / Settings OK 42`（colima 虚拟化 CPU 下明显慢于宿主机 375ms）
  - `/vision/detect` dog.jpg：wall 244ms / detect 139ms，5 个对象与宿主机一致（bicycle 0.8871 / car 0.7034 / cat 0.5757 / dog 0.5194 / truck 0.5058）
  - `/vision/find_color` 蓝色矩形 → `(30,20) #4D8DFF`；`find_image` 自匹配 score=1.0

## 性能实验记录

- CPU 默认（宿主机 M 系列）：生成图热态 319–473ms（多次抖动）；真机 1080×2340 截图 390–439ms；`intra_op_num_threads=4/2`、`use_cls=false` 无稳定收益（330–538ms）
- CoreML EP（`EngineConfig.onnxruntime.use_coreml=true`）：首次编译 6673ms；小图热态 222–347ms，但真机大图 732–861ms（反而慢于 CPU）→ 未设为默认，保持 CPU
- 图片降采样（RapidOCR `Global.max_side_len` 默认 2000）：max_side 1600/1280/960/720 实测 302–641ms 且部分文字识别变差（状态栏乱码）→ 不做默认降采样，推荐调用方用 `roi` 缩小区域

## 控制面集成

- 配置 `PHONECTL_VISION_URL=http://127.0.0.1:8850` 后，`build_chain` 的 `"ocr"` 感知器自动切换为 `RemoteOcrPerceiver`（`phonectl/perceive/ocr_remote.py`），替代 macOS Vision；未配置时保持原 `OcrPerceiver`。
- `RemoteOcrPerceiver` 用服务返回的 `width/height` 把像素框归一化为 `BBox`，打分逻辑与本地 OCR 一致，返回 `LocateResult(source="ocr", raw={ocr_confidence, engine, remote:true})`。

## 局限

- 仅接入 YOLOX-Tiny（mAP 32.8）512/640 尺寸模型未实测；自定义类别模型需同时改 `labels`（当前按 COCO 80 类校验）
- RapidOCR 延迟未做进一步优化；仅 CPU 实测；Docker 镜像约 980MB
- 未提供 docker-compose/Helm 与模型缓存卷（`download_models.py` 已做 SHA-256 校验）
