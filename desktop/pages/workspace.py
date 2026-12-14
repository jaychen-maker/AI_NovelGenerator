# desktop/pages/workspace.py
# -*- coding: utf-8 -*-
"""写作台：打开章节、正文展示、段落级问题标记、流式生成占位与停止保留。"""

from __future__ import annotations

import os
from typing import Any, Dict, List

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ainovel.quality.style import split_paragraphs
from ainovel.util import atomic_write_text, count_cjk_words

from .. import theme
from ..services import engine_bridge
from ..widgets import page_header

SOURCE_LABELS = {"final": "终稿", "draft": "草稿", "partial": "占位残留", "": "无正文"}
SEVERITY_ORDER = {"blocker": 0, "major": 1, "minor": 2}


class WorkspacePage(QWidget):
    def __init__(self, window) -> None:
        super().__init__()
        self.window = window
        self._current_chapter: int | None = None
        self._issues: List[Dict[str, Any]] = []
        self._worker: engine_bridge.MockStreamWorker | None = None
        self._stream_text = ""
        self.focused_paragraph: int | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)
        layout.addWidget(page_header(
            "写作台",
            "正文只读展示 + 规则/检测问题定位；流式生成为 mock 占位，停止后保留已写内容到 drafts/NNNN.partial.md。",
        ))

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.chapter_combo = QComboBox()
        self.chapter_combo.setMinimumWidth(260)
        self.open_btn = QPushButton("打开章节")
        self.open_btn.clicked.connect(self.open_selected_chapter)
        self.generate_btn = QPushButton("生成（mock 流式占位）")
        self.generate_btn.setObjectName("primary")
        self.generate_btn.clicked.connect(self.start_generation)
        self.stop_btn = QPushButton("停止并保留")
        self.stop_btn.setObjectName("danger")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_generation)
        controls.addWidget(self.chapter_combo)
        controls.addWidget(self.open_btn)
        controls.addWidget(self.generate_btn)
        controls.addWidget(self.stop_btn)
        controls.addStretch(1)
        layout.addLayout(controls)

        self.status_label = QLabel("尚未打开项目")
        self.status_label.setObjectName("muted")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        splitter = QSplitter(Qt.Horizontal)
        self.editor = QTextEdit()
        self.editor.setReadOnly(True)
        self.editor.setPlaceholderText("打开一章查看正文；v0.3 暂不在写作台直接编辑。")
        splitter.addWidget(self.editor)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(6)
        self.issue_title = QLabel("问题（0）")
        self.issue_title.setObjectName("muted")
        self.issue_list = QListWidget()
        self.issue_list.itemClicked.connect(self._jump_to_issue)
        right_layout.addWidget(self.issue_title)
        right_layout.addWidget(self.issue_list)
        splitter.addWidget(right)
        splitter.setSizes([820, 320])
        layout.addWidget(splitter, 1)

        self.window.project_opened.connect(self.refresh)

    # ------------------------------------------------------------------ 章节列表
    def refresh(self) -> None:
        project_dir = self.window.project_dir
        self.chapter_combo.clear()
        if not project_dir:
            self.status_label.setText("尚未打开项目")
            return
        try:
            snapshot = engine_bridge.project_snapshot(project_dir)
        except Exception as error:
            self.status_label.setText(f"读取章表失败：{type(error).__name__}: {error}")
            return
        for row in snapshot["chapters"]:
            self.chapter_combo.addItem(
                f"第 {row['chapter']:03d} 章 · {row['title'] or '未命名'}　[{row['status']}]",
                row["chapter"],
            )
        if self._current_chapter is None and self.chapter_combo.count():
            self.chapter_combo.setCurrentIndex(0)

    def open_selected_chapter(self) -> None:
        chapter = self.chapter_combo.currentData()
        if chapter is not None:
            self.open_chapter(int(chapter))

    def open_chapter(self, chapter: int) -> bool:
        project_dir = self.window.project_dir
        if not project_dir:
            self.status_label.setText("先打开项目")
            return False
        try:
            payload = engine_bridge.chapter_text(project_dir, chapter)
            issues, error = engine_bridge.chapter_issues(project_dir, chapter)
        except Exception as exc:
            QMessageBox.critical(self, "打开章节失败", f"{type(exc).__name__}: {exc}")
            return False
        self._current_chapter = int(chapter)
        index = self.chapter_combo.findData(int(chapter))
        if index >= 0:
            self.chapter_combo.setCurrentIndex(index)
        self.editor.setPlainText(payload["text"])
        self._issues = issues
        self._populate_issues(issues)
        self._highlight_issues(self.editor.toPlainText(), issues)
        source = SOURCE_LABELS.get(payload["source"], payload["source"] or "无正文")
        self.status_label.setText(
            f"第 {chapter} 章 · {source} · {payload['words']} 字"
            + (f" · 审校提示：{error}" if error else "")
        )
        return True

    # ------------------------------------------------------------------ 问题
    def _populate_issues(self, issues: List[Dict[str, Any]]) -> None:
        self.issue_list.clear()
        ordered = sorted(
            issues,
            key=lambda item: (SEVERITY_ORDER.get(item.get("severity"), 3), item.get("paragraph") or 0),
        )
        for issue in ordered:
            paragraph = issue.get("paragraph")
            marker = "" if paragraph is not None else "（整章）"
            item = QListWidgetItem(
                f"[{issue.get('severity') or 'minor'}] {issue.get('code')}{marker}\n{issue.get('message') or ''}"
            )
            item.setData(Qt.UserRole, paragraph)
            item.setToolTip(str(issue.get("suggestion") or ""))
            self.issue_list.addItem(item)
        self.issue_title.setText(f"问题（{len(ordered)}）")

    def _highlight_issues(self, text: str, issues: List[Dict[str, Any]]) -> None:
        paragraphs = split_paragraphs(text or "")
        colors = theme.colors(self.window.theme_mode)
        selections: List[QTextEdit.ExtraSelection] = []
        for issue in issues:
            paragraph = issue.get("paragraph")
            if not isinstance(paragraph, int) or paragraph < 0 or paragraph >= len(paragraphs):
                continue
            start, end, _para = paragraphs[paragraph]
            selection = QTextEdit.ExtraSelection()
            cursor = QTextCursor(self.editor.document())
            cursor.setPosition(int(start))
            cursor.setPosition(int(end), QTextCursor.KeepAnchor)
            selection.cursor = cursor
            fmt = QTextCharFormat()
            base = colors["bad"] if issue.get("severity") == "blocker" else colors["warn"]
            color = QColor(base)
            color.setAlpha(46 if self.window.theme_mode == "dark" else 60)
            fmt.setBackground(color)
            selection.format = fmt
            selections.append(selection)
        self.editor.setExtraSelections(selections)

    def _jump_to_issue(self, item: QListWidgetItem) -> None:
        paragraph = item.data(Qt.UserRole)
        if not isinstance(paragraph, int):
            return
        paragraphs = split_paragraphs(self.editor.toPlainText())
        if paragraph < 0 or paragraph >= len(paragraphs):
            return
        start, _end, _para = paragraphs[paragraph]
        cursor = QTextCursor(self.editor.document())
        cursor.setPosition(int(start))
        self.editor.setTextCursor(cursor)
        self.editor.ensureCursorVisible()

    def focus_paragraph(self, paragraph: int) -> bool:
        """把光标定位到第 N 段（从 0 开始），供体检中心跳转。"""
        if not isinstance(paragraph, int):
            return False
        paragraphs = split_paragraphs(self.editor.toPlainText())
        if paragraph < 0 or paragraph >= len(paragraphs):
            return False
        start, _end, _para = paragraphs[paragraph]
        cursor = QTextCursor(self.editor.document())
        cursor.setPosition(int(start))
        self.editor.setTextCursor(cursor)
        self.editor.ensureCursorVisible()
        self.focused_paragraph = paragraph
        return True

    def refresh_highlights(self) -> None:
        self._highlight_issues(self.editor.toPlainText(), self._issues)

    # ------------------------------------------------------------------ 流式占位
    def start_generation(self) -> bool:
        project_dir = self.window.project_dir
        chapter = self._current_chapter
        if not project_dir or chapter is None:
            self.status_label.setText("先打开一章，再开始生成")
            return False
        if self._worker is not None and self._worker.isRunning():
            return False
        try:
            plan = engine_bridge.plan_for(project_dir, chapter)
        except Exception as error:
            self.status_label.setText(f"读取章表失败：{type(error).__name__}: {error}")
            return False

        self.editor.clear()
        self._stream_text = ""
        self._issues = []
        self._populate_issues([])
        self.generate_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.status_label.setText(f"第 {chapter} 章 · mock 流式生成中…（占位，不发真实请求）")

        worker = engine_bridge.MockStreamWorker(plan)
        worker.chunk.connect(self._on_chunk)
        worker.finished_text.connect(self._on_stream_finished)
        self._worker = worker
        worker.start()
        return True

    def _on_chunk(self, piece: str) -> None:
        self._stream_text += piece
        cursor = self.editor.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.insertText(piece)
        self.editor.setTextCursor(cursor)

    def _on_stream_finished(self, text: str, stopped: bool) -> None:
        self._worker = None
        self.generate_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        chapter = self._current_chapter
        saved_path = ""
        if text.strip() and chapter is not None:
            store_path = os.path.join(self.window.project_dir, "drafts", f"{chapter:04d}.partial.md")
            atomic_write_text(store_path, text.strip() + "\n")
            saved_path = f"drafts/{chapter:04d}.partial.md"
        words = count_cjk_words(text)
        prefix = "已停止" if stopped else "占位生成完成"
        self.status_label.setText(
            f"第 {chapter} 章 · {prefix}，保留 {words} 字"
            + (f" → {saved_path}" if saved_path else "（没有内容可保存）")
        )
        self._issues = []
        self._populate_issues([])

    def stop_generation(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.request_stop()
            self.status_label.setText("正在停止：保留已写内容…")
            self.stop_btn.setEnabled(False)

    def shutdown(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.request_stop()
            self._worker.wait(3000)
