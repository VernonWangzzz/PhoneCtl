// JS 兼容别名层（ES5）：host_bridge 与 Android JsRuntime prelude 共用语义
// 仅提供基于现有 phone-ctl JS API 的别名，不改变原有 API。
function logd(m) { console.log(String(m)); }
function logi(m) { console.log(String(m)); }
function logw(m) { console.log(String(m)); }
function loge(m) { console.log(String(m)); }
function oge(m) { console.log(String(m)); }
function toast(m) { console.log("[toast] " + String(m)); return true; }
function back() { return press('BACK'); }
function home() { return press('HOME'); }
function launchApp(pkg) { return launch(String(pkg)); }
function getPackageName() { return currentPackage(); }
function setText(s) { return text(String(s)); }
function inputText(s) { return setText(s); }
function clickColor(color, tolerance, roi) {
  var r = findColor(color, tolerance, roi);
  return r ? tap(r.nx, r.ny) : false;
}
