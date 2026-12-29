# iphone-use（随包内置精简副本）

来源：上游 [zhongerxin/iPhone-use](https://github.com/zhongerxin/iPhone-use)（MIT，见 `LICENSE`）。
这里只打包 WDA 路线需要的纯 Python MCP server（`server/`）与元数据；`assets/`、`tests/`、`ui/`、`experiments/` 等未包含。
`server/iphone_use.py` 是「零第三方依赖」的 Python 脚本，冻结态由 `phonectl run-py` 用内置 Python 运行时执行。

注意：WDA（WebDriverAgent）首次构建/签名仍需要本机 Xcode（`xcodebuild`）；不想装 Xcode 请走内置 CoreDevice（pymobiledevice3，无需 Xcode）。
