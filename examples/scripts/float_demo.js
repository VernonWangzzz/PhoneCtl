// 悬浮窗（需 SYSTEM_ALERT_WINDOW 权限）或 Toast：显示 2 秒后关闭
showFloat("等待点击", "phone-ctl 示例", [{ id: "ok", text: "确定" }]);
sleep(2000);
hideFloat();
toast("示例结束");
true;
