# ainovel/__init__.py
# -*- coding: utf-8 -*-
"""ainovel —— 无 GUI 的长篇小说生成引擎（v0.1 核心闭环）。

设计约束（技术方案 v1）：
- 纯标准库，可离线运行；不依赖任何桌面 GUI 框架。
- 生成逻辑全部可通过 `ainovel.api` 与 `python -m ainovel.cli` 调用。
- 事实层写入统一经过 store/bible.py（复用 novel_generator.story_bible 的增量账本）。
"""

__version__ = "0.1.0"
__all__ = ["__version__"]
