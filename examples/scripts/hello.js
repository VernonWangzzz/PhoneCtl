// 最小示例：日志 + 参数运算（经 Agent 执行，结果取最后表达式）
console.log("hello phone-ctl: " + (params.name || "world"));
(params.a || 1) * 2;
