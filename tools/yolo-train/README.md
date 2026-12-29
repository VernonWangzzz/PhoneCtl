# tools/yolo-train — YOLO 数据集工具与评估（M20）

`yolo_tool.py`（零重依赖；评估用现有 YOLOX ONNX 服务，避开 Ultralytics AGPL）：

## 子命令

```bash
# 1) 标注转换 → YOLO 目录（images/{train,val} + labels/{train,val} + data.yaml）
.venv/bin/python tools/yolo-train/yolo_tool.py convert --annotations ls.json --images-dir raw/ --out dataset/ --split 0.8
# 支持自动识别：Label Studio JSON（rectangle 百分比坐标）/ COCO JSON / CVAT XML；--format labelstudio|coco|cvat 可强制

# 2) 校验（data.yaml、图片/标签、5 列、类别越界、坐标 0..1、类别分布、孤立标签警告）
.venv/bin/python tools/yolo-train/yolo_tool.py check --dataset dataset/ --json

# 3) 平铺 images/ + labels/ 切分 train/val
.venv/bin/python tools/yolo-train/yolo_tool.py split --images-dir images/ --labels-dir labels/ --out dataset/ --split 0.8 --names person,dog

# 4) 用 YOLOX ONNX 在数据集上评估 mAP@0.5
PHONECTL_YOLO_MODEL=$HOME/.cache/phonectl/yolox_tiny.onnx \
  .venv/bin/python tools/yolo-train/yolo_tool.py eval --dataset dataset/ --split val --conf 0.3 --iou 0.5 --out report.json
```

- `convert`：Label Studio 百分比坐标按原图宽高换算；COCO `bbox` 像素；CVAT `box` 像素；按 `--seed` 确定性切分；缺图记入 `skipped_missing`；输出含 `check` 校验结果
- `check`：返回 `{ok,error_count,errors,warnings,images,boxes,unlabeled_images,classes,class_counts}`；有错误退出码 1
- `eval`：仅用 YOLOX ONNX（`services/vision/yolo_onnx.py`）；逐类别贪心匹配 IoU≥阈值、all-point 插值 AP、`map50` = 有 GT 类别 AP 均值；输出 `per_class{ap,precision,recall,gt,tp,fp}`；无模型时退出码 2

## 实测/测试

`tests/test_yolo_tool.py` 6 passed：Label Studio/COCO/CVAT 转换与坐标换算、缺图路径、`check` 坏标签（越界/坐标/列数/缺目录）、`split` 确定性与比例、IoU/compute_ap（完美/重复检测/未检出/无 GT 误检）、CLI convert/check、`evaluate` 用假检测器跑通 mAP=1 并落盘 JSON。

## 训练 / 导出 / int8 量化（`train.py`，2026-12-23，可选 extra `[train]`）

```bash
.venv/bin/pip install torch onnx onnxruntime     # 或 pip install -e '.[train]'
cd tools/yolo-train
# 1) 训练轻量 anchor-free 检测器（写 best.pt + train_report.json）
python train.py train --dataset dataset/ --out runs/demo --epochs 40 --imgsz 64 --batch-size 4 --base-channels 8
# 2) 导出 ONNX（opset 17，两个输出 boxes/scores，写 model.onnx.meta.json）
python train.py export --ckpt runs/demo/best.pt --out runs/demo/model.onnx
# 3) onnxruntime 动态 int8 量化（写 model.int8.onnx + meta）
python train.py quantize --onnx runs/demo/model.onnx --out runs/demo/model.int8.onnx
# 4) 单图推理（.pt / .onnx / int8 .onnx 均可）
python train.py predict --model runs/demo/model.onnx --image dataset/images/val/img00.png --conf 0.2
# 5) 在 YOLO 数据集上评估 mAP@0.5（复用 yolo_tool.evaluate）
python train.py eval-model --model runs/demo/model.onnx --dataset dataset/ --split val --conf 0.3
```

- **定位（如实）**：`YoloLiteNet` 是轻量 anchor-free 单阶段检测器（3 尺度 stride 8/16/32、center-cell 分配、BCE+回归 L1、随机水平翻转），**不是 YOLOX 官方实现**（无 CSPDarknet/SimOTA/Mosaic/MixUp）；沿用 YOLO 数据目录（`data.yaml` + `images|labels/{train,val}`，归一化 cx cy w h）。适合小数据集快速自训闭环。
- **导出格式**：自有 ONNX 格式（输入 `images` [B,3,S,S]，输出 `boxes` 归一化 xyxy [B,N,4]、`scores` [B,N,C]；`N=sum(grid)`，64px 时 N=84），与 `services/vision` 的 YOLOX-Tiny ONNX 解码格式不同，**不能直接替换服务模型**；有 `--conf/--nms` 后处理（逐类阈值 + 类无关 NMS）与 `<onnx>.meta.json`（imgsz/names/base_channels/format）。
- 训练默认在 CPU 上跑；`train` 的 `--base-channels` 默认 16，测试用 8 加速。
- 实测（2026-12-23，本机 torch 2.16.0 / onnx 1.24.0 / onnxruntime 1.32.0，合成 6 训练 + 2 验证 64×64 红色方块 1 类）：训练 40 epoch **0.87s**（loss 1.3346→0.4549）；导出 ONNX 261,546 字节（0.31s，`onnx.checker` + onnxruntime 加载通过）；int8 量化 156,309 字节（**0.598×**，0.08s）；`eval-model` train split FP32 **mAP@0.5 0.8644**、int8 mAP@0.5 **0.8644**；推理可检出 `red_square`。
- `tests/test_yolo_train_pipeline.py` 1 passed（缺 torch/onnx/onnxruntime 时 skip）：生成合成数据集 → 训练（loss 下降）→ 导出 → 量化（体积变小）→ `.pt/.onnx/int8` 推理均检出 → FP32/int8 评估 mAP@0.5 → CLI predict/eval-model → 缺 torch 报错返回 2。
- 未做（如实）：官方 YOLOX 训练复现/GPU 混合精度/多卡/数据增强增强（Mosaic/MixUp/旋转框）、模型剪枝、与 `services/vision` YOLOX 解码格式的统一、CI 默认安装 torch（CI 中该测试 skip）。
