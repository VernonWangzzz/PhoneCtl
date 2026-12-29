// Android 设置搜索示例（需系统语言为中文；真机已在 SM-S931U 实测过同类步骤）
launch("com.android.settings");
if (!waitText("设置", 6000)) { throw new Error("未进入设置页"); }
if (!clickText("搜索设置", 4000)) { throw new Error("没找到搜索设置"); }
sleep(300);
text("蓝牙");
sleep(900);
var t = screenText();
console.log("screenText length=" + t.length + ", has蓝牙=" + (t.indexOf("蓝牙") >= 0));
t.indexOf("蓝牙") >= 0;
