// phone-ctl Agent JS API 类型声明（Rhino，ES5 语义）
// 来源：agents/android/app/src/main/java/io/phonectl/agent/JsRuntime.kt（JS_PRELUDE + AgentJsHost）
//      与 docs/protocol/agent-v1.md §3.2
//
// 用法：
//   /// <reference path="path/to/phonectl.d.ts" />
// 或 tsconfig.json: { "files": ["phonectl.d.ts", "main.js"], "compilerOptions": { "allowJs": true, "checkJs": true } }
// 注意：脚本执行环境是 Rhino + ES5，没有 Promise/fetch/let/class/箭头函数/模板字符串。

/** 脚本入参：`phonectl js --params '{...}'` 或 run 接口 `params` 字段（JSON 解析后的对象）。 */
interface PhonectlParams {
  [key: string]: any;
}
declare const params: PhonectlParams;

/** 屏幕坐标归一化系数（0..1），手势/点击都使用归一化坐标。 */
declare type Norm = number;
/** 像素矩形：`[x, y, width, height]`（节点 rect 与 findColor/findImage 的 ROI 均用像素）。 */
declare type PixelRect = [number, number, number, number];

/** 节点选择器（字段为 AND 关系；text 精确匹配 label/value，id 为包含匹配，excludeText 排除）。 */
interface PhonectlNodeSelector {
  /** 精确匹配节点 label 或 value。 */
  text?: string;
  /** 包含匹配（label/value/name 拼接后）。别名：contains / text_contains。 */
  textContains?: string;
  contains?: string;
  text_contains?: string;
  /** 正则包含匹配。别名：regex / text_matches。 */
  textMatches?: string;
  regex?: string;
  text_matches?: string;
  /** 描述包含匹配（label/value）。别名：descContains。 */
  desc?: string;
  descContains?: string;
  /** 资源 id 包含匹配。 */
  id?: string;
  /** 类名简单名匹配（如 "Button"）。别名：class。 */
  className?: string;
  class?: string;
  clickable?: boolean;
  enabled?: boolean;
  visible?: boolean;
  /** 命中文字包含该词则排除。别名：exclude_text。 */
  excludeText?: string;
  exclude_text?: string;
}

/** 选择器可以传对象，也可以直接传 JSON 字符串。 */
declare type Selector = string | PhonectlNodeSelector;

/** 节点快照（无障碍树）。rect 单位像素：[left, top, width, height]。 */
interface PhonectlNode {
  type: string;
  label: string;
  name: string;
  value: string;
  rect: PixelRect;
  clickable: boolean;
  enabled: boolean;
  visible: boolean;
}

/** 找色结果；找不到时便捷函数返回 null。 */
interface PhonectlColorHit {
  found: true;
  /** 命中像素坐标（px）。 */
  x: number;
  y: number;
  /** 归一化坐标（0..1）。 */
  nx: number;
  ny: number;
  color: string;
  took_ms: number;
}

/** 多点找色偏移点（首点为锚点）。 */
interface PhonectlColorOffset {
  dx: number;
  dy: number;
  /** 颜色 `#RRGGBB`。 */
  color: string;
  /** 单点容差（可选，默认取函数参数）。 */
  tolerance?: number;
}

/** 悬浮窗按钮。 */
interface PhonectlFloatButton {
  id: string;
  text: string;
}

/** OCR 文本块（bbox 为归一化坐标 0..1）。 */
interface PhonectlOcrBlock {
  text: string;
  confidence: number;
  bbox: { x: number; y: number; w: number; h: number };
}

/** OpenCV 找图结果（screenshot 像素坐标 rect + 归一化中心 nx/ny）。 */
interface PhonectlImageHit {
  found: true;
  score: number;
  x: number;
  y: number;
  w: number;
  h: number;
  rect: PixelRect;
  nx: number;
  ny: number;
  scale: number;
}

/** 设备文件条目（根目录：getExternalFilesDir()/phonectl）。 */
interface PhonectlFileEntry {
  name: string;
  path: string;
  is_dir: boolean;
  size: number;
  mtime_ms: number;
}

/**
 * Java 桥对象（AgentJsHost）：原生方法返回 JSON 字符串/布尔值；
 * 一般直接用下方全局便捷函数（已做 JSON.parse/默认参数），仅在需要原始 JSON 时用 device.*。
 */
interface PhonectlDeviceBridge {
  tap(x: Norm, y: Norm): boolean;
  longTap(x: Norm, y: Norm, durationMs: number): boolean;
  swipe(x1: Norm, y1: Norm, x2: Norm, y2: Norm): boolean;
  log(line: string): void;
  screenText(): string;
  /** 返回节点 JSON 字符串（找不到返回空串）。 */
  findNode(selectorJson: string, timeoutMs: number): string;
  clickNode(selectorJson: string, timeoutMs: number): boolean;
  clickText(text: string, timeoutMs: number): boolean;
  waitText(text: string, timeoutMs: number): boolean;
  text(value: string): boolean;
  press(key: string): boolean;
  launch(pkg: string): boolean;
  sleep(ms: number): boolean;
  currentPackage(): string;
  /** 返回 JSON 字符串 `{found,...}`。 */
  findColor(color: string, tolerance: number, roiJson: string): string;
  /** 返回 JSON 字符串 `{found,...}`。 */
  findMultiColor(colorsJson: string, tolerance: number, roiJson: string): string;
  floatShow(title: string, text: string): boolean;
  floatShowButtons(title: string, text: string, buttonsJson: string): boolean;
  floatShowHtml(title: string, html: string, width: number, height: number): boolean;
  floatUpdate(text: string): boolean;
  floatHide(): boolean;
  toast(text: string): boolean;
  /** 返回 JSON 字符串 `{blocks:[...], count, took_ms}`。 */
  ocr(lang: string): string;
  /** 返回 JSON 字符串 `{found,...}`。 */
  findImage(templateB64: string, threshold: number, roiJson: string): string;
  setClipboard(text: string): boolean;
  getClipboard(): string;
  openUrl(url: string): boolean;
  pushGallery(filename: string, mime: string, dataB64: string): boolean;
  filePush(path: string, dataB64: string): boolean;
  filePull(path: string): string;
  fileList(path: string): string;
  fileDelete(path: string): boolean;
}
declare const device: PhonectlDeviceBridge;

/** 日志（输出到控制面事件 event:log，`phonectl js` 会打印 [log] 行；Rhino 预置仅 log，无 warn/error）。 */
interface Console {
  log(message: any): void;
}
declare var console: Console;

// ---------------------------------------------------------------- 全局便捷函数
/** 轮询查找节点（timeoutMs=0 只查一次）；找不到返回 null。 */
declare function find(sel: Selector, timeoutMs?: number): PhonectlNode | null;
/** 等待节点出现（默认 6000ms）；找不到返回 null。 */
declare function waitFor(sel: Selector, timeoutMs?: number): PhonectlNode | null;
/** 找到节点并点击其中心（默认 3000ms；失败返回 false，不盲点）。 */
declare function click(sel: Selector, timeoutMs?: number): boolean;
/** 按文字点击（精确优先、其次包含；默认 6000ms）。 */
declare function clickText(text: string, timeoutMs?: number): boolean;
/** 等待文字出现（默认 6000ms），只等待不点击。 */
declare function waitText(text: string, timeoutMs?: number): boolean;
/** 长按（归一化坐标，固定 600ms）。 */
declare function longTap(x: Norm, y: Norm): boolean;
/** 输入文本（ACTION_SET_TEXT，失败回退剪贴板粘贴/自定义 IME）。 */
declare function text(s: string): boolean;
/** 系统按键：home / back / recents / notifications / quick_settings。 */
declare function press(key: string): boolean;
/** 启动 App（包名）。 */
declare function launch(pkg: string): boolean;
/** 当前窗口包名。 */
declare function currentPackage(): string;
declare function setClipboard(s: string): boolean;
declare function getClipboard(): string;
declare function openUrl(url: string): boolean;
/** 写入相册（Android 10+ MediaStore）。 */
declare function pushGallery(filename: string, mime: string, dataB64: string): boolean;
/** 设备文件写入（base64；根目录 files/phonectl，≤16MB）。 */
declare function filePush(path: string, b64: string): boolean;
/** 设备文件读取（返回 base64 字符串）。 */
declare function filePull(path: string): string;
/** 列目录（默认根）；解析失败返回空数组。 */
declare function fileList(path?: string): PhonectlFileEntry[];
declare function fileDelete(path: string): boolean;
/** 阻塞等待（毫秒；Agent 上限 60s）。 */
declare function sleep(ms: number): boolean;
/** 当前屏幕全部文本（无障碍树拼接）。 */
declare function screenText(): string;

/** 设备端找色：命中返回 ColorHit，找不到 null。tolerance 0..255（默认 12），roi=[x,y,w,h] 像素。 */
declare function findColor(color: string, tolerance?: number, roi?: PixelRect): PhonectlColorHit | null;
/** 设备端多点找色：首点为锚点，命中返回锚点 ColorHit，找不到 null。 */
declare function findMultiColor(colors: PhonectlColorOffset[], tolerance?: number, roi?: PixelRect): PhonectlColorHit | null;
/** 找到颜色即点击命中点（归一化），找不到返回 false。 */
declare function clickColor(color: string, tolerance?: number, roi?: PixelRect): boolean;

/** 原生悬浮窗（需 SYSTEM_ALERT_WINDOW 权限）；buttons 渲染可点击按钮，点击发 ui.float.click 并默认隐藏。 */
declare function showFloat(text: string, title?: string, buttons?: PhonectlFloatButton[]): boolean;
declare function updateFloat(text: string): boolean;
declare function hideFloat(): boolean;
/** 系统 Toast。 */
declare function toast(text: string): boolean;
/** WebView HTML 模板悬浮窗（width/height 单位 dp，默认 720×480）；页面内用 phonectl.emit/close。 */
declare function showHtml(html: string, title?: string, width?: number, height?: number): boolean;

/** 控制面 OCR（macOS Vision，默认语言 `zh-Hans,en-US`）；失败返回空数组。 */
declare function ocr(lang?: string): PhonectlOcrBlock[];
/** OCR 结果拼成一段文本（空格分隔）。 */
declare function ocrText(lang?: string): string;
/** 控制面 OpenCV 多尺度找图（默认阈值 0.8）；找不到/纯色模板返回 null。templateB64 为模板 PNG base64。 */
declare function findImage(templateB64: string, threshold?: number, roi?: PixelRect): PhonectlImageHit | null;


// ---------------------------------------------------------------- JS 兼容别名（2026-12-23）
/** 兼容别名：console.log。 */
declare function logd(m: any): void;
declare function logi(m: any): void;
declare function logw(m: any): void;
declare function loge(m: any): void;
declare function oge(m: any): void;
/** 兼容别名：press('BACK') / press('HOME')。 */
declare function back(): boolean;
declare function home(): boolean;
/** 兼容别名：launch(pkg)。 */
declare function launchApp(pkg: string): boolean;
/** 兼容别名：currentPackage()。 */
declare function getPackageName(): string;
/** 兼容别名：text(s)（主机侧不支持时明确报错）。 */
declare function setText(s: string): boolean;
declare function inputText(s: string): boolean;
