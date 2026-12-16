# desktop/__init__.py
# -*- coding: utf-8 -*-
"""AINovel 桌面端（v0.3）：PySide6 外壳，进程内调用 ainovel 引擎。

本包只做界面与交互编排，不复制任何生成/账本/检索业务逻辑：
所有写作、审校、章表与项目状态都走 `ainovel.api` 与 `ainovel.store`。
"""

__version__ = "0.7.7"
__all__ = ["__version__"]
