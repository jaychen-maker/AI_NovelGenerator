# desktop/__main__.py
# -*- coding: utf-8 -*-
"""启动入口：`python -m desktop`。

PySide6 是可选依赖；缺依赖时给出明确安装提示并以退出码 2 结束，
不抛一整屏 traceback。
"""

from __future__ import annotations

import sys

INSTALL_HINT = (
    "AINovel 桌面端需要 PySide6（v0.3 起使用 PySide6，旧 CustomTkinter 界面不再内置）。\n"
    "请先安装：\n"
    "    python3 -m pip install PySide6\n"
    "macOS 若提示缺少图形库，请确认已登录桌面会话；Linux 无显示器时可用\n"
    "    QT_QPA_PLATFORM=offscreen python3 -m desktop\n"
    "仅做冒烟测试。"
)


def _load_app():
    """单独抽出以便测试「缺 PySide6 时给安装提示」的分支。"""
    from .app import main as run_app

    return run_app


def main() -> int:
    try:
        run_app = _load_app()
    except ModuleNotFoundError as error:
        if (error.name or "").split(".")[0] == "PySide6":
            print(INSTALL_HINT, file=sys.stderr)
            return 2
        raise
    except ImportError as error:  # 部分平台以 ImportError 形式报缺库
        if "PySide6" in str(error):
            print(INSTALL_HINT, file=sys.stderr)
            return 2
        raise
    return int(run_app())


if __name__ == "__main__":
    raise SystemExit(main())
