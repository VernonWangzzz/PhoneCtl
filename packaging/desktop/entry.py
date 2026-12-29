"""PyInstaller 打包入口：等价于 `python -m phonectl`。"""
import sys

from phonectl.cli import main

if __name__ == "__main__":
    sys.exit(main())
