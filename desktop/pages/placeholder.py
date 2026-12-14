# desktop/pages/placeholder.py
# -*- coding: utf-8 -*-
"""占位页：导航与信息架构先立住，功能按 v0.4+ 切片补。"""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from ..widgets import card, page_header


class PlaceholderPage(QWidget):
    def __init__(self, title: str, subtitle: str, planned: list[str]) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)
        layout.addWidget(page_header(title, subtitle))

        body, body_layout = card()
        heading = QLabel("本轮占位；已预留导航与接口")
        heading.setObjectName("statValue")
        body_layout.addWidget(heading)
        for line in planned:
            item = QLabel(f"· {line}")
            item.setWordWrap(True)
            body_layout.addWidget(item)
        body_layout.addStretch(1)
        layout.addWidget(body, 1)
