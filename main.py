# main.py
# -*- coding: utf-8 -*-
"""旧版 CustomTkinter 入口（历史代码，不再随核心依赖安装）。

推荐入口：`python -m desktop`。旧界面依赖见 requirements-legacy.txt。
"""
import sys

INSTALL_HINT = (
    "旧版 CustomTkinter 界面缺少依赖：{error}\n"
    "推荐使用新桌面端：python -m desktop\n"
    "如确需尝试旧界面（历史代码，可能不再兼容）：\n"
    "    python -m pip install -r requirements-legacy.txt"
)


def main():
    try:
        import customtkinter as ctk
        from ui import NovelGeneratorGUI
    except (ModuleNotFoundError, ImportError) as error:
        print(INSTALL_HINT.format(error=error), file=sys.stderr)
        return 2

    # 日志与 config.json 只在真正启动时初始化，导入本模块不产生 CWD 文件
    from novel_generator.common import setup_logging
    from config_manager import load_config

    setup_logging()
    load_config("config.json")

    app = ctk.CTk()
    gui = NovelGeneratorGUI(app)
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
