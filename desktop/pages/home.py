# desktop/pages/home.py
# -*- coding: utf-8 -*-
"""首页：项目总览、快捷入口、最近章节。"""

from __future__ import annotations

from typing import Any, Dict

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..services import engine_bridge
from ..widgets import card, page_header, stat_block


class HomePage(QWidget):
    def __init__(self, window) -> None:
        super().__init__()
        self.window = window
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)
        layout.addWidget(page_header(
            "首页", f"v{__version__}　项目总览与快捷入口；从向导建项目，章表写作，体检中心查问题。"))

        self.open_btn = QPushButton("打开项目")
        self.open_btn.clicked.connect(self.window.open_project_dialog)
        self.new_btn = QPushButton("新建 demo 项目")
        self.new_btn.clicked.connect(self.window.create_demo_project)
        self.next_btn = QPushButton("继续下一章")
        self.next_btn.setObjectName("primary")
        self.next_btn.clicked.connect(self.window.run_next_chapter)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addWidget(self.open_btn)
        actions.addWidget(self.new_btn)
        actions.addWidget(self.next_btn)
        actions.addStretch(1)
        layout.addLayout(actions)

        top = QHBoxLayout()
        top.setSpacing(16)
        project_card, project_layout = card()
        project_title = QLabel("当前项目")
        project_title.setObjectName("muted")
        self.path_label = QLabel("还没有打开项目")
        self.path_label.setObjectName("pathLabel")
        self.path_label.setWordWrap(True)
        self.meta_label = QLabel("点「打开项目」，或新建一个 mock demo。")
        self.meta_label.setWordWrap(True)
        project_layout.addWidget(project_title)
        project_layout.addWidget(self.path_label)
        project_layout.addWidget(self.meta_label)
        project_layout.addStretch(1)
        top.addWidget(project_card, 3)

        stats_card, stats_layout = card()
        stats_title = QLabel("进度与成本")
        stats_title.setObjectName("muted")
        stats_layout.addWidget(stats_title)
        stat_row = QHBoxLayout()
        stat_row.setSpacing(24)
        progress_box, self.progress_value = stat_block("已提交 / 总章数")
        words_box, self.words_value = stat_block("总字数")
        tokens_box, self.tokens_value = stat_block("累计 tokens")
        cost_box, self.cost_value = stat_block("累计成本 (USD)")
        for box in (progress_box, words_box, tokens_box, cost_box):
            stat_row.addWidget(box)
        stat_row.addStretch(1)
        stats_layout.addLayout(stat_row)
        stats_layout.addStretch(1)
        top.addWidget(stats_card, 4)
        layout.addLayout(top)

        recent_card, recent_layout = card()
        recent_title = QLabel("最近章节")
        recent_title.setObjectName("muted")
        recent_layout.addWidget(recent_title)
        self.recent_list = QListWidget()
        self.recent_list.setMinimumHeight(180)
        self.recent_list.itemDoubleClicked.connect(self._open_recent)
        recent_layout.addWidget(self.recent_list)
        layout.addWidget(recent_card, 1)

        self.window.project_opened.connect(self.refresh)
        self.refresh()

    # ------------------------------------------------------------------ 数据
    def refresh(self) -> None:
        project_dir = self.window.project_dir
        self.next_btn.setEnabled(bool(project_dir))
        self.recent_list.clear()
        if not project_dir:
            self.path_label.setText("还没有打开项目")
            self.meta_label.setText("点「打开项目」，或新建一个 mock demo。")
            for label in (self.progress_value, self.words_value, self.tokens_value, self.cost_value):
                label.setText("—")
            return
        try:
            snapshot = engine_bridge.project_snapshot(project_dir)
        except Exception as error:
            QMessageBox.critical(self, "读取项目失败", f"{type(error).__name__}: {error}")
            return

        self.path_label.setText(project_dir)
        stats: Dict[str, Any] = snapshot.get("stats") or {}
        self.meta_label.setText(
            f"模型 provider：{snapshot.get('provider') or '—'}　"
            f"最后提交章：{snapshot.get('last_committed_chapter') or '—'}"
        )
        self.progress_value.setText(f"{snapshot['committed']} / {snapshot['total']}")
        self.words_value.setText(str(sum(row["words"] for row in snapshot["chapters"])))
        self.tokens_value.setText(str(stats.get("tokens_total") or 0))
        self.cost_value.setText(f"{float(stats.get('cost_total_usd') or 0):.4f}")

        status_labels = {
            "committed": "已提交", "drafted": "草稿", "planned": "已规划",
            "needs_review": "待人工确认", "pending": "待写",
        }
        # 优先展示已有产出的章节，避免「最近章节」被未写的后几章占满
        written = [row for row in snapshot["chapters"] if row["status"] != "pending"]
        recent = (written or snapshot["chapters"])[-8:]
        for row in recent:
            item = QListWidgetItem(
                f"第 {row['chapter']:03d} 章 · {row['title'] or '未命名'}　"
                f"[{status_labels.get(row['status'], row['status'])}]　{row['words']} 字"
            )
            item.setData(Qt.UserRole, row["chapter"])
            self.recent_list.addItem(item)

    def _open_recent(self, item: QListWidgetItem) -> None:
        chapter = item.data(Qt.UserRole)
        if chapter is None:
            return
        self.window.show_page("workspace")
        self.window.workspace.open_chapter(int(chapter))
