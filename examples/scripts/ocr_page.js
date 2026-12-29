// 视觉桥 OCR（经控制面 vision.ocr 或 macOS Vision）：返回识别块数组，打印前 3 块
var blocks = ocr(params.lang || "");
console.log("ocr blocks=" + blocks.length);
if (blocks.length > 3) blocks.slice(0, 3); else blocks;
