# main.py
# -*- coding: utf-8 -*-
import customtkinter as ctk
from ui import NovelGeneratorGUI


def main():
    # 日志与 config.json 只在真正启动时初始化，导入本模块不产生 CWD 文件
    from novel_generator.common import setup_logging
    from config_manager import load_config

    setup_logging()
    load_config("config.json")

    app = ctk.CTk()
    gui = NovelGeneratorGUI(app)
    app.mainloop()


if __name__ == "__main__":
    main()
