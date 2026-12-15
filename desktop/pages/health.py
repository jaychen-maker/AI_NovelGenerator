# desktop/pages/health.py
# -*- coding: utf-8 -*-
"""体检中心：一致性规则 + 文风规则，按严重度排序，定位到章节段落，支持单条忽略。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..services import engine_bridge, user_config
from ..widgets import page_header

SEVERITY_LABELS = {"blocker": "阻断", "major": "严重", "minor": "提示"}
SOURCE_LABELS = {"rule": "规则", "style": "文风", "reviewer": "评审"}


class HealthPage(QWidget):
    def __init__(self, window) -> None:
        super().__init__()
        self.window = window
        self.items: List[Dict[str, Any]] = []
        self.ignored_count = 0
        self.last_report: Dict[str, Any] = {}
        self.last_review: Dict[str, Any] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)
        layout.addWidget(page_header(
            "体检中心",
            "规则与文风检查 + 设置里的校验角色 LLM 评审；合并去重、按严重度排序，"
            "点「位置」列跳到写作台对应段落。评审不可用时只显示规则结果并标注原因。",
        ))

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.rerun_btn = QPushButton("重新体检")
        self.rerun_btn.setObjectName("primary")
        self.rerun_btn.clicked.connect(self.run_check)
        self.locate_btn = QPushButton("定位到段落")
        self.locate_btn.clicked.connect(self.locate_selected)
        self.ignore_btn = QPushButton("忽略选中")
        self.ignore_btn.clicked.connect(self.ignore_selected)
        controls.addWidget(self.rerun_btn)
        controls.addWidget(self.locate_btn)
        controls.addWidget(self.ignore_btn)
        controls.addStretch(1)
        layout.addLayout(controls)

        self.summary = QLabel("尚未打开项目")
        self.summary.setObjectName("muted")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["严重度", "位置", "来源", "代码", "问题"])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.Stretch)
        self.table.cellClicked.connect(self._on_cell_clicked)
        self.table.cellDoubleClicked.connect(lambda row, _col: self.locate_issue(row))
        layout.addWidget(self.table, 1)

        self.window.project_opened.connect(self.run_check)

    # ------------------------------------------------------------------ 体检
    def refresh(self) -> Dict[str, Any]:
        return self.run_check()

    def run_check(self) -> Dict[str, Any]:
        project_dir = self.window.project_dir
        self.table.setRowCount(0)
        self.items = []
        if not project_dir:
            self.summary.setText("尚未打开项目")
            return {}
        ignored = list(self.window.user_config.get("ignored_issues") or [])
        roles = user_config.engine_roles_config(self.window.user_config)
        reviewer = user_config.find_role(self.window.user_config, "reviewer")
        try:
            report = engine_bridge.health_report(project_dir, ignored, roles=roles, reviewer=reviewer)
        except Exception as error:
            self.summary.setText(f"体检失败：{type(error).__name__}: {error}")
            return {}
        self.last_report = report
        self.last_review = report.get("review") or {}
        self.ignored_count = int(report.get("ignored_count") or 0)
        self.items = [item for item in report["items"] if not item.get("ignored")]
        for row, item in enumerate(self.items):
            self.table.insertRow(row)
            severity = SEVERITY_LABELS.get(item.get("severity"), item.get("severity") or "")
            chapter = int(item.get("chapter") or 0)
            paragraph = item.get("paragraph")
            location = f"第 {chapter} 章"
            if isinstance(paragraph, int):
                location += f" · 第 {paragraph + 1} 段"
            cells = [
                severity,
                location,
                SOURCE_LABELS.get(str(item.get("kind") or ""), "规则"),
                str(item.get("code") or ""),
                str(item.get("message") or ""),
            ]
            for column, text in enumerate(cells):
                cell = QTableWidgetItem(text)
                cell.setData(Qt.UserRole, row)
                self.table.setItem(row, column, cell)
        by = report.get("by_severity") or {}
        self.summary.setText(
            f"扫描 {report.get('scanned_chapters') or 0} 章 · "
            f"阻断 {by.get('blocker', 0)} / 严重 {by.get('major', 0)} / 提示 {by.get('minor', 0)}"
            f"　·　已忽略 {self.ignored_count}　·　{self._review_text()}"
            + ("" if self.items else "　·　没有待处理问题")
        )
        return report

    def _review_text(self) -> str:
        review = self.last_review or {}
        if not review.get("enabled"):
            return "评审：未启用（在设置里配置「校验」角色）"
        model = review.get("model") or "reviewer"
        degraded = list(review.get("degraded") or [])
        if degraded:
            reason = degraded[0]
            if len(degraded) > 1:
                reason += f" 等 {len(degraded)} 处"
            return f"评审：{model} 不可用/降级，仅规则结果（{reason}）"
        return f"评审：{model} · {review.get('chapters') or 0} 章 · {review.get('issues') or 0} 条"

    # ------------------------------------------------------------------ 定位 / 忽略
    def _selected_row(self) -> Optional[int]:
        rows = self.table.selectionModel().selectedRows()
        if rows:
            return rows[0].row()
        return None

    def locate_selected(self) -> bool:
        row = self._selected_row()
        return self.locate_issue(row) if row is not None else False

    def locate_issue(self, row: int) -> bool:
        if not (0 <= row < len(self.items)):
            return False
        item = self.items[row]
        chapter = int(item.get("chapter") or 0)
        if not self.window.workspace.open_chapter(chapter):
            return False
        self.window.show_page("workspace")
        paragraph = item.get("paragraph")
        if isinstance(paragraph, int):
            self.window.workspace.focus_paragraph(paragraph)
        return True

    def _on_cell_clicked(self, row: int, column: int) -> None:
        if column in (1, 4):
            self.locate_issue(row)

    def ignore_selected(self) -> bool:
        row = self._selected_row()
        if row is None or not (0 <= row < len(self.items)):
            self.summary.setText("先选中一条问题再忽略")
            return False
        key = self.items[row].get("key")
        if not key:
            return False
        ignored = list(self.window.user_config.get("ignored_issues") or [])
        if key not in ignored:
            ignored.append(key)
        self.window.user_config["ignored_issues"] = ignored
        try:
            self.window.persist_user_config()
        except Exception as error:
            self.summary.setText(f"忽略失败：{type(error).__name__}: {error}")
            return False
        self.run_check()
        return True
