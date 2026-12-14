# desktop/command_palette.py
# -*- coding: utf-8 -*-
"""⌘K / Ctrl+K 命令面板（v0.3 先留可用接口）。

用法：MainWindow 每次打开时构造命令列表 [(名称, 分类, 回调)]，
面板只负责过滤与选择，不执行任何业务逻辑。
"""

from __future__ import annotations

from typing import Callable, List, Sequence, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
)

Command = Tuple[str, str, Callable[[], None]]


class CommandPalette(QDialog):
    def __init__(self, commands: Sequence[Command], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("命令面板")
        self.setModal(True)
        self.resize(560, 420)
        self.commands: List[Command] = list(commands)
        self.chosen: Command | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        hint = QLabel("输入关键词过滤；↑↓ 选择，Enter 执行，Esc 关闭")
        hint.setObjectName("muted")
        layout.addWidget(hint)
        self.input = QLineEdit()
        self.input.setPlaceholderText("例如：写作台、重跑、切换主题…")
        self.input.textChanged.connect(self._apply_filter)
        layout.addWidget(self.input)

        self.list = QListWidget()
        self.list.itemActivated.connect(self._activate)
        layout.addWidget(self.list, 1)
        self._apply_filter("")
        self.input.setFocus()

    def _apply_filter(self, text: str) -> None:
        keyword = (text or "").strip().lower()
        self.list.clear()
        for index, (name, category, _callback) in enumerate(self.commands):
            haystack = f"{name} {category}".lower()
            if keyword and keyword not in haystack:
                continue
            item = QListWidgetItem(f"{name}　[{category}]")
            item.setData(Qt.UserRole, index)
            self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(0)

    def _activate(self, item: QListWidgetItem) -> None:
        index = item.data(Qt.UserRole)
        if isinstance(index, int) and 0 <= index < len(self.commands):
            self.chosen = self.commands[index]
        self.accept()

    def selected_command(self) -> Command | None:
        return self.chosen
