# desktop/pages/bible.py
# -*- coding: utf-8 -*-
"""设定库：人物 / 关系 / 世界观规则 / 伏笔四类账本的列表与详情编辑。"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..services import bible_bridge
from ..widgets import page_header


class BiblePage(QWidget):
    def __init__(self, window) -> None:
        super().__init__()
        self.window = window
        self.category = "characters"
        self.rows: List[Dict[str, Any]] = []
        self.overview: Dict[str, Any] = {}
        self.last_issues: List[Dict[str, Any]] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)
        layout.addWidget(page_header(
            "设定库",
            "人物、关系、世界观规则、伏笔四类结构化账本；保存前先校验，ERROR 不写回 story_bible。",
        ))

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.category_combo = QComboBox()
        for key, meta in bible_bridge.CATEGORIES.items():
            self.category_combo.addItem(meta["label"], key)
        self.category_combo.currentIndexChanged.connect(self._on_category_changed)
        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.clicked.connect(self.refresh)
        controls.addWidget(QLabel("分类"))
        controls.addWidget(self.category_combo)
        controls.addWidget(self.refresh_btn)
        controls.addStretch(1)
        layout.addLayout(controls)

        self.summary = QLabel("尚未打开项目")
        self.summary.setObjectName("muted")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        splitter = QSplitter()
        self.item_list = QListWidget()
        self.item_list.currentRowChanged.connect(self._show_current)
        splitter.addWidget(self.item_list)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(8)
        self.info = QLabel("选择一条记录查看详情")
        self.info.setObjectName("muted")
        self.info.setWordWrap(True)
        self.editor = QPlainTextEdit()
        self.editor.setFont(QFont("Menlo", 11))
        self.editor.setPlaceholderText("条目 JSON；改完点「保存并校验」。")
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.save_btn = QPushButton("保存并校验")
        self.save_btn.setObjectName("primary")
        self.save_btn.clicked.connect(self.save_current)
        buttons.addWidget(self.save_btn)
        buttons.addStretch(1)
        self.validation = QPlainTextEdit()
        self.validation.setReadOnly(True)
        self.validation.setMaximumHeight(110)
        self.validation.setPlaceholderText("校验结果")
        right_layout.addWidget(self.info)
        right_layout.addWidget(self.editor, 1)
        right_layout.addLayout(buttons)
        right_layout.addWidget(QLabel("校验结果"))
        right_layout.addWidget(self.validation)
        splitter.addWidget(right)
        splitter.setSizes([360, 820])
        layout.addWidget(splitter, 1)

        self.window.project_opened.connect(self.refresh)

    # ------------------------------------------------------------------ 刷新
    def refresh(self) -> None:
        project_dir = self.window.project_dir
        self.item_list.clear()
        if not project_dir:
            self.summary.setText("尚未打开项目")
            self.editor.clear()
            return
        try:
            self.overview = bible_bridge.load_overview(project_dir)
        except Exception as error:
            self.summary.setText(f"读取设定库失败：{type(error).__name__}: {error}")
            return
        self.rows = list(self.overview["categories"].get(self.category) or [])
        for row in self.rows:
            self.item_list.addItem(QListWidgetItem(row["label"]))
        counts = self.overview.get("counts") or {}
        self.summary.setText(
            "　·　".join(f"{bible_bridge.CATEGORIES[key]['label']} {counts.get(key, 0)}"
                         for key in bible_bridge.CATEGORIES)
        )
        self._show_validation(self.overview.get("validation") or [])
        if self.rows:
            self.item_list.setCurrentRow(0)
        else:
            self.info.setText("该分类暂无记录")
            self.editor.setPlainText("{}")

    def select_category(self, category: str) -> bool:
        index = self.category_combo.findData(category)
        if index < 0:
            return False
        self.category_combo.setCurrentIndex(index)
        return True

    def _on_category_changed(self, _index: int) -> None:
        self.category = self.category_combo.currentData() or "characters"
        self.refresh()

    def _show_current(self, row: int) -> None:
        if not (0 <= row < len(self.rows)):
            return
        item = self.rows[row]
        payload = item.get("payload") or {}
        if self.category == "characters":
            history = item.get("state_history") or []
            self.info.setText(
                f"状态：{item.get('status') or 'unknown'}　·　最后出场："
                f"第 {item.get('last_seen_chapter') or '—'} 章　·　状态变更 {len(history)} 条"
            )
        elif self.category == "relations":
            history = item.get("history") or []
            changes = "；".join(
                f"第 {entry.get('chapter')} 章 {entry.get('change') or entry.get('to') or ''}"
                for entry in history[-3:]
            )
            self.info.setText(f"关系变更历史 {len(history)} 条" + (f"：{changes}" if changes else ""))
        elif self.category == "rules":
            self.info.setText(f"规则类型：{payload.get('type') or '—'}　·　"
                              f"hard={payload.get('hard')}　·　状态：{payload.get('status') or '—'}")
        else:
            self.info.setText(f"埋设：第 {payload.get('setup_chapter') or '—'} 章　·　"
                              f"回收窗口：{payload.get('due') or '—'}　·　状态：{payload.get('status')}")
        self.editor.setPlainText(json.dumps(payload, ensure_ascii=False, indent=2))

    def _show_validation(self, issues: List[Dict[str, Any]]) -> None:
        self.last_issues = list(issues)
        if not issues:
            self.validation.setPlainText("校验通过：0 个问题")
            return
        lines = [f"[{item.get('level')}] {item.get('code')} {item.get('message')}"
                 for item in issues]
        self.validation.setPlainText("\n".join(lines[:80]))

    # ------------------------------------------------------------------ 保存
    def save_current(self) -> bool:
        project_dir = self.window.project_dir
        if not project_dir:
            self.summary.setText("先打开项目")
            return False
        row = self.item_list.currentRow()
        if not (0 <= row < len(self.rows)):
            self.summary.setText("先选中一条记录")
            return False
        try:
            payload = json.loads(self.editor.toPlainText())
        except json.JSONDecodeError as error:
            self.validation.setPlainText(f"JSON 解析失败：第 {error.lineno} 行 {error.msg}")
            return False
        try:
            ok, result = bible_bridge.save_entry(
                project_dir, self.category, int(self.rows[row]["index"]), payload,
            )
        except Exception as error:
            self.validation.setPlainText(f"保存失败：{type(error).__name__}: {error}")
            return False
        self._show_validation(result.get("issues") or [])
        if not ok:
            self.summary.setText("未保存：存在 ERROR，修正后再试")
            return False
        self.summary.setText("已保存并写回 story_bible")
        self.refresh()
        self.item_list.setCurrentRow(row)
        return True
