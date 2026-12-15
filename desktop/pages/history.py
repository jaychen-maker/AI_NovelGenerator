# desktop/pages/history.py
# -*- coding: utf-8 -*-
"""版本历史：章节目录 + 每章版本列表（草稿 / 终稿 / 修订 / 分支）+ 段级差异 + 恢复新分支。

恢复只新增一条 `branch` 版本记录，旧版本与 chapters/、drafts/ 里的原稿都不动。
"""

from __future__ import annotations

import html
from typing import Any, Dict, List, Optional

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

from ainovel.store.versions import KIND_LABELS

from ..services import engine_bridge
from ..widgets import page_header


def _escape(text: str) -> str:
    return html.escape(text or "").replace("\n", "<br/>")


def render_diff_html(comparison: Dict[str, Any]) -> str:
    """把段级 opcodes 渲染成红/绿 HTML；equal 段保留作上下文。"""
    old_label = comparison.get("old_label") or "（无上一版）"
    new_label = comparison.get("new_label") or ""
    stats = comparison.get("stats") or {}
    head = (
        f"<p style='color:#8a8f98;'>{_escape(old_label)} → {_escape(new_label)}　·　"
        f"新增 {stats.get('added', 0)} 段 / 删除 {stats.get('removed', 0)} 段 / "
        f"改写 {stats.get('changed', 0)} 段</p><hr/>"
    )
    if not comparison.get("ops"):
        return head + "<p style='color:#8a8f98;'>没有可比较的段落（其中一版为空或只有一版）。</p>"

    parts: List[str] = [head]
    for op in comparison.get("ops") or []:
        tag = op.get("op")
        if tag == "equal":
            for para in op.get("old") or []:
                parts.append(f"<p style='color:#8a8f98;'>{_escape(para)}</p>")
        elif tag == "delete":
            for para in op.get("old") or []:
                parts.append(
                    "<p style='color:#d05c5c;text-decoration:line-through;'>[-] "
                    f"{_escape(para)}</p>"
                )
        elif tag == "insert":
            for para in op.get("new") or []:
                parts.append(f"<p style='color:#3fa46a;'>[+] {_escape(para)}</p>")
        else:  # replace
            for para in op.get("old") or []:
                parts.append(
                    "<p style='color:#d05c5c;text-decoration:line-through;'>[~] "
                    f"{_escape(para)}</p>"
                )
            for para in op.get("new") or []:
                parts.append(f"<p style='color:#3fa46a;'>[~] {_escape(para)}</p>")
    return "".join(parts)


class HistoryPage(QWidget):
    def __init__(self, window) -> None:
        super().__init__()
        self.window = window
        self.versions: List[Dict[str, Any]] = []
        self.last_comparison: Dict[str, Any] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)
        layout.addWidget(page_header(
            "版本历史",
            "每章保留草稿、终稿、修订与分支版本；按段落对比差异，恢复只开新分支，不删除原稿。",
        ))

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.chapter_combo = QComboBox()
        self.chapter_combo.setMinimumWidth(260)
        self.chapter_combo.currentIndexChanged.connect(self.load_versions)
        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.clicked.connect(self.refresh)
        self.compare_btn = QPushButton("对比上一版")
        self.compare_btn.clicked.connect(self.compare_previous)
        self.current_btn = QPushButton("对比当前正文")
        self.current_btn.clicked.connect(self.compare_current)
        self.restore_btn = QPushButton("恢复为新分支")
        self.restore_btn.setObjectName("primary")
        self.restore_btn.clicked.connect(self.restore_selected)
        self.open_btn = QPushButton("在写作台打开")
        self.open_btn.clicked.connect(self.open_selected)
        for widget in (self.chapter_combo, self.refresh_btn, self.compare_btn,
                       self.current_btn, self.restore_btn, self.open_btn):
            controls.addWidget(widget)
        controls.addStretch(1)
        layout.addLayout(controls)

        self.status_label = QLabel("尚未打开项目")
        self.status_label.setObjectName("muted")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        splitter = QSplitter(Qt.Horizontal)
        self.version_list = QListWidget()
        self.version_list.currentRowChanged.connect(self._on_select)
        splitter.addWidget(self.version_list)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(6)
        self.info = QLabel("选择左侧版本查看差异")
        self.info.setObjectName("muted")
        self.info.setWordWrap(True)
        self.diff_view = QTextBrowser()
        self.diff_view.setOpenExternalLinks(False)
        right_layout.addWidget(self.info)
        right_layout.addWidget(self.diff_view, 1)
        splitter.addWidget(right)
        splitter.setSizes([380, 800])
        layout.addWidget(splitter, 1)

        self.window.project_opened.connect(self.refresh)

    # ------------------------------------------------------------------ 刷新
    def refresh(self) -> None:
        project_dir = self.window.project_dir
        if not project_dir:
            self.status_label.setText("尚未打开项目")
            return
        current = self.chapter_combo.currentData()
        self.chapter_combo.blockSignals(True)
        self.chapter_combo.clear()
        try:
            snapshot = engine_bridge.project_snapshot(project_dir)
        except Exception as error:
            self.chapter_combo.blockSignals(False)
            self.status_label.setText(f"读取章表失败：{type(error).__name__}: {error}")
            return
        for row in snapshot["chapters"]:
            self.chapter_combo.addItem(
                f"第 {row['chapter']:03d} 章 · {row['title'] or '未命名'}", row["chapter"],
            )
        if current is not None:
            index = self.chapter_combo.findData(current)
            if index >= 0:
                self.chapter_combo.setCurrentIndex(index)
        self.chapter_combo.blockSignals(False)
        self.load_versions()

    def load_versions(self) -> None:
        project_dir = self.window.project_dir
        chapter = self.chapter_combo.currentData()
        self.version_list.clear()
        self.versions = []
        self.last_comparison = {}
        self.diff_view.clear()
        if not project_dir or chapter is None:
            self.status_label.setText("先打开项目并选择章节")
            self.info.setText("选择左侧版本查看差异")
            return
        try:
            self.versions = engine_bridge.version_list(project_dir, int(chapter))
        except Exception as error:
            self.status_label.setText(f"读取版本失败：{type(error).__name__}: {error}")
            return
        if not self.versions:
            self.status_label.setText(f"第 {chapter} 章还没有版本记录；生成或保存草稿后会出现在这里。")
            self.info.setText("暂无版本")
            return
        for row in self.versions:
            label = KIND_LABELS.get(row.get("kind"), row.get("kind") or "")
            stamp = str(row.get("created_at") or "").replace("T", " ")[:16]
            note = f"　·　{row.get('note')}" if row.get("note") else ""
            item = QListWidgetItem(f"[{label}] {row.get('id')}　{stamp}　{row.get('chars')} 字{note}")
            item.setData(Qt.UserRole, row.get("id"))
            self.version_list.addItem(item)
        self.version_list.setCurrentRow(0)
        self.status_label.setText(
            f"第 {chapter} 章 · 共 {len(self.versions)} 个版本（最新在前）"
        )

    # ------------------------------------------------------------------ 选择 / 对比
    def _selected(self) -> Optional[Dict[str, Any]]:
        row = self.version_list.currentRow()
        if 0 <= row < len(self.versions):
            return self.versions[row]
        return None

    def _on_select(self, row: int) -> None:
        if not (0 <= row < len(self.versions)):
            return
        item = self.versions[row]
        self.info.setText(
            f"类型：{KIND_LABELS.get(item.get('kind'), item.get('kind'))}　·　"
            f"版本 {item.get('id')}　·　分支 {item.get('branch') or 'main'}　·　"
            f"父版本 {item.get('parent') or '—'}　·　{item.get('chars')} 字"
            + (f"　·　{item.get('note')}" if item.get("note") else "")
        )
        self.compare_previous()

    def compare_previous(self) -> Dict[str, Any]:
        project_dir = self.window.project_dir
        chapter = self.chapter_combo.currentData()
        item = self._selected()
        if not project_dir or chapter is None or not item:
            return {}
        try:
            comparison = engine_bridge.version_compare(
                project_dir, int(chapter), str(item.get("id")), against="previous",
            )
        except Exception as error:
            self.status_label.setText(f"对比失败：{type(error).__name__}: {error}")
            return {}
        self.last_comparison = comparison
        self.diff_view.setHtml(render_diff_html(comparison))
        return comparison

    def compare_current(self) -> Dict[str, Any]:
        project_dir = self.window.project_dir
        chapter = self.chapter_combo.currentData()
        item = self._selected()
        if not project_dir or chapter is None or not item:
            return {}
        try:
            current_text = self.window.workspace.editor.toPlainText()
            comparison = engine_bridge.version_compare(
                project_dir, int(chapter), str(item.get("id")), against="current",
                current_text=current_text,
            )
        except Exception as error:
            self.status_label.setText(f"对比失败：{type(error).__name__}: {error}")
            return {}
        self.last_comparison = comparison
        self.diff_view.setHtml(render_diff_html(comparison))
        return comparison

    # ------------------------------------------------------------------ 恢复 / 打开
    def restore_selected(self) -> bool:
        project_dir = self.window.project_dir
        chapter = self.chapter_combo.currentData()
        item = self._selected()
        if not project_dir or chapter is None or not item:
            self.status_label.setText("先选择一个版本")
            return False
        try:
            created = engine_bridge.version_restore(project_dir, int(chapter), str(item.get("id")))
        except Exception as error:
            self.status_label.setText(f"恢复失败：{type(error).__name__}: {error}")
            return False
        self.load_versions()
        self.status_label.setText(
            f"已从版本 {item.get('id')} 新建分支 {created.get('branch')}（{created.get('id')}）；"
            "原稿与旧版本均未删除，可继续对比或保存为草稿。"
        )
        for index, row in enumerate(self.versions):
            if row.get("id") == created.get("id"):
                self.version_list.setCurrentRow(index)
                break
        return True

    def open_selected(self) -> bool:
        project_dir = self.window.project_dir
        chapter = self.chapter_combo.currentData()
        item = self._selected()
        if not project_dir or chapter is None or not item:
            return False
        payload = engine_bridge.version_load(project_dir, int(chapter), str(item.get("id")))
        if not payload.get("text"):
            self.status_label.setText("该版本没有正文")
            return False
        self.window.show_page("workspace")
        self.window.workspace.load_version_text(int(chapter), payload["text"])
        return True
