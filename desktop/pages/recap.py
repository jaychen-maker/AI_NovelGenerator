# desktop/pages/recap.py
# -*- coding: utf-8 -*-
"""前情回顾：按 L0 章 / L1 五章 / L2 十章 / L3 卷浏览摘要。"""

from __future__ import annotations

from typing import Any, Dict, List

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ..services import engine_bridge
from ..widgets import page_header

LEVEL_LABELS = {"L0": "L0 章摘要", "L1": "L1 五章", "L2": "L2 十章", "L3": "L3 卷"}


class RecapPage(QWidget):
    def __init__(self, window) -> None:
        super().__init__()
        self.window = window
        self.levels: Dict[str, List[Dict[str, Any]]] = {key: [] for key in LEVEL_LABELS}
        self.counts: Dict[str, int] = {key: 0 for key in LEVEL_LABELS}
        self.blocks: List[Dict[str, Any]] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)
        layout.addWidget(page_header(
            "前情回顾",
            "L0 每章 → L1 每 5 章 → L2 每 10 章 → L3 每卷；重写章节后对应块会标记 stale。",
        ))

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.level_combo = QComboBox()
        for level, label in LEVEL_LABELS.items():
            self.level_combo.addItem(label, level)
        self.level_combo.currentIndexChanged.connect(self._on_level_changed)
        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.clicked.connect(self.refresh)
        controls.addWidget(QLabel("层级"))
        controls.addWidget(self.level_combo)
        controls.addWidget(self.refresh_btn)
        controls.addStretch(1)
        layout.addLayout(controls)

        self.summary = QLabel("尚未打开项目")
        self.summary.setObjectName("muted")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        splitter = QSplitter()
        self.block_list = QListWidget()
        self.block_list.currentRowChanged.connect(self._show_block)
        splitter.addWidget(self.block_list)
        self.detail = QTextBrowser()
        self.detail.setOpenExternalLinks(False)
        self.detail.setPlaceholderText("选择左侧摘要块查看详情")
        splitter.addWidget(self.detail)
        splitter.setSizes([300, 820])
        layout.addWidget(splitter, 1)

        self.window.project_opened.connect(self.refresh)

    # ------------------------------------------------------------------ 数据
    def refresh(self) -> None:
        project_dir = self.window.project_dir
        self.block_list.clear()
        self.detail.clear()
        if not project_dir:
            self.summary.setText("尚未打开项目")
            return
        try:
            payload = engine_bridge.recap_blocks(project_dir)
        except Exception as error:
            self.summary.setText(f"读取摘要失败：{type(error).__name__}: {error}")
            return
        self.levels = payload["levels"]
        self.counts = payload["counts"]
        self.level_combo.blockSignals(True)
        current = self.level_combo.currentData()
        self.level_combo.clear()
        for level, label in LEVEL_LABELS.items():
            self.level_combo.addItem(f"{label}（{self.counts.get(level, 0)}）", level)
        index = self.level_combo.findData(current)
        self.level_combo.setCurrentIndex(index if index >= 0 else 0)
        self.level_combo.blockSignals(False)
        level = self.level_combo.currentData()
        self._update_summary(level)
        self._load_level(level)

    def _update_summary(self, level: str) -> None:
        self.summary.setText(
            "　·　".join(f"{level_key} {self.counts.get(level_key, 0)}" for level_key in LEVEL_LABELS)
            + f"　·　当前 {level}"
        )

    def select_level(self, level: str) -> bool:
        index = self.level_combo.findData(level)
        if index < 0:
            return False
        self.level_combo.setCurrentIndex(index)
        return True

    def _on_level_changed(self, _index: int) -> None:
        level = self.level_combo.currentData()
        if level:
            self._load_level(level)

    def _load_level(self, level: str) -> None:
        self._update_summary(level)
        self.block_list.clear()
        self.blocks = list(self.levels.get(level) or [])
        for block in self.blocks:
            badge = " · stale" if block.get("stale") else ""
            item = QListWidgetItem(f"{block.get('label') or ''}{badge}")
            item.setToolTip(block.get("summary") or "")
            self.block_list.addItem(item)
        if self.blocks:
            self.block_list.setCurrentRow(0)
        else:
            self.detail.setHtml("<p>该层级暂无摘要。先完成对应章节的 commit。</p>")

    def _show_block(self, row: int) -> None:
        if not (0 <= row < len(self.blocks)):
            return
        block = self.blocks[row]
        parts = [f"<h3>{block.get('label') or ''}（{block.get('level')}）</h3>"]
        if block.get("stale"):
            parts.append(
                f"<p><b>stale</b>：{block.get('stale_reason') or '覆盖章节被重写，等待重算'}</p>"
            )
        parts.append(f"<p>{block.get('summary') or '（无摘要）'}</p>")
        threads = block.get("open_threads") or []
        if threads:
            parts.append("<p><b>未回收线索</b></p><ul>"
                         + "".join(f"<li>{thread}</li>" for thread in threads[:12]) + "</ul>")
        events = block.get("events") or []
        if events:
            parts.append("<p><b>事件</b></p><ul>")
            for event in events[:16]:
                text = event.get("summary") if isinstance(event, dict) else str(event)
                if text:
                    parts.append(f"<li>{text}</li>")
            parts.append("</ul>")
        parts.append(
            f"<p style='color:gray'>revision {block.get('revision')} · "
            f"{block.get('updated_at') or ''}</p>"
        )
        self.detail.setHtml("".join(parts))
