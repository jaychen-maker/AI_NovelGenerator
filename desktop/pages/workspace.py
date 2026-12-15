# desktop/pages/workspace.py
# -*- coding: utf-8 -*-
"""写作台：打开章节、正文编辑、段落级问题标记、span 修订、真实/mock 流式与停止保留。

- 正文可编辑；「保存草稿」只写 drafts/NNNN.draft.md 并记一条版本；
- 「应用修订建议」按问题 span 只替换该片段，保存为 revision 版本；
- 终稿仍由引擎 commit 写 chapters/ 并走账本校验，本页不直接写终稿；
- 生成：设置里的主笔是 mock 时走占位流式，否则走真实 OpenAI 兼容 / Ollama 流式。
"""

from __future__ import annotations

from typing import Any, Dict, List

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QInputDialog,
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

from ainovel.quality.reviser import apply_span_revision
from ainovel.quality.style import split_paragraphs
from ainovel.util import count_cjk_words

from .. import theme
from ..services import engine_bridge, user_config
from ..widgets import page_header

SOURCE_LABELS = {"final": "终稿", "draft": "草稿", "partial": "占位残留", "": "无正文"}
SEVERITY_ORDER = {"blocker": 0, "major": 1, "minor": 2}


class WorkspacePage(QWidget):
    def __init__(self, window) -> None:
        super().__init__()
        self.window = window
        self._current_chapter: int | None = None
        self._issues: List[Dict[str, Any]] = []
        self._worker: Any = None
        self._stream_text = ""
        self._audited_text = ""
        self._dirty = False
        self.focused_paragraph: int | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)
        layout.addWidget(page_header(
            "写作台",
            "正文可编辑：保存草稿只写 drafts/，应用修订只改问题 span；终稿仍走引擎 commit 与账本校验。"
            "停止流式会把已写内容保留到 drafts/NNNN.partial.md。",
        ))

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.chapter_combo = QComboBox()
        self.chapter_combo.setMinimumWidth(240)
        self.open_btn = QPushButton("打开章节")
        self.open_btn.clicked.connect(self.open_selected_chapter)
        self.generate_btn = QPushButton("生成（mock 流式）")
        self.generate_btn.setObjectName("primary")
        self.generate_btn.clicked.connect(self.start_generation)
        self.stop_btn = QPushButton("停止并保留")
        self.stop_btn.setObjectName("danger")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_generation)
        self.save_btn = QPushButton("保存草稿")
        self.save_btn.clicked.connect(self.save_draft)
        self.revise_btn = QPushButton("应用修订建议")
        self.revise_btn.clicked.connect(self.apply_selected_revision)
        for widget in (self.chapter_combo, self.open_btn, self.generate_btn, self.stop_btn,
                       self.save_btn, self.revise_btn):
            controls.addWidget(widget)
        controls.addStretch(1)
        layout.addLayout(controls)

        self.status_label = QLabel("尚未打开项目")
        self.status_label.setObjectName("muted")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        splitter = QSplitter(Qt.Horizontal)
        self.editor = QTextEdit()
        self.editor.setReadOnly(False)
        self.editor.setPlaceholderText("打开一章后可直接改段落；改完点「保存草稿」写回 drafts/NNNN.draft.md。")
        self.editor.textChanged.connect(self._on_text_changed)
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

    # ------------------------------------------------------------------ 状态提示
    def _notify(self, kind: str, title: str, detail: str = "") -> None:
        """镜像到窗口顶部常驻横幅；失败不会被后续消息覆盖。"""
        banner = getattr(self.window, "banner", None)
        if banner is not None:
            banner.show_status(kind, title, detail, source="写作台")

    def _set_busy(self, busy: bool) -> None:
        self.generate_btn.setEnabled(not busy)
        self.stop_btn.setEnabled(busy)
        self.save_btn.setEnabled(not busy)
        self.revise_btn.setEnabled(not busy)

    # ------------------------------------------------------------------ 章节列表
    def refresh(self) -> None:
        project_dir = self.window.project_dir
        self.chapter_combo.clear()
        self._update_generate_label()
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

    def _update_generate_label(self) -> None:
        role = user_config.find_role(self.window.user_config, "writer")
        provider = str(role.get("provider") or "mock")
        self.generate_btn.setText("生成（mock 流式）" if provider == "mock" else "生成（流式）")
        self.generate_btn.setToolTip(
            "mock 不联网；其它 provider 走设置里的主笔角色（LM Studio / Ollama / 云端 OpenAI 兼容）"
        )

    def open_selected_chapter(self) -> None:
        chapter = self.chapter_combo.currentData()
        if chapter is not None:
            self.open_chapter(int(chapter))

    def open_chapter(self, chapter: int) -> bool:
        project_dir = self.window.project_dir
        if not project_dir:
            self.status_label.setText("先打开项目")
            self._notify("warning", "还没有打开项目", "先在首页打开或新建项目")
            return False
        try:
            payload = engine_bridge.chapter_text(project_dir, chapter)
            issues, error = engine_bridge.chapter_issues(project_dir, chapter)
        except Exception as exc:
            QMessageBox.critical(self, "打开章节失败", f"{type(exc).__name__}: {exc}")
            self._notify("danger", f"第 {chapter} 章打开失败", f"{type(exc).__name__}: {exc}")
            return False
        self._current_chapter = int(chapter)
        index = self.chapter_combo.findData(int(chapter))
        if index >= 0:
            self.chapter_combo.setCurrentIndex(index)
        self.editor.setPlainText(payload["text"])
        self._audited_text = payload["text"]
        self._dirty = False
        self._issues = issues
        self._populate_issues(issues)
        self._highlight_issues(self.editor.toPlainText(), issues)
        source = SOURCE_LABELS.get(payload["source"], payload["source"] or "无正文")
        self.status_label.setText(
            f"第 {chapter} 章 · {source} · {payload['words']} 字"
            + (f" · 审校提示：{error}" if error else "")
        )
        self._notify(
            "warning" if error else "info",
            f"已打开第 {chapter} 章（{source}，{payload['words']} 字）",
            f"审校提示：{error}" if error else "正文可编辑，保存草稿只写 drafts/",
        )
        return True

    def load_version_text(self, chapter: int, text: str) -> bool:
        """把版本历史里的内容载入编辑器；不写盘，等用户自己保存草稿。"""
        self._current_chapter = int(chapter)
        index = self.chapter_combo.findData(int(chapter))
        if index >= 0:
            self.chapter_combo.setCurrentIndex(index)
        self.editor.setPlainText(text or "")
        self._audited_text = ""
        self._dirty = True
        self._issues = []
        self._populate_issues([])
        self.editor.setExtraSelections([])
        self.status_label.setText(
            f"第 {chapter} 章 · 已载入历史版本（未保存）；改完点「保存草稿」，终稿仍需引擎 commit。"
        )
        return True

    # ------------------------------------------------------------------ 编辑 / 保存
    def _on_text_changed(self) -> None:
        self._dirty = True
        # 正文改动后旧偏移失效，先清掉高亮，保存草稿重新审校后再标
        self.editor.setExtraSelections([])

    def save_draft(self) -> bool:
        return self._persist("draft", "写作台保存草稿")

    def _persist(self, kind: str, note: str) -> bool:
        project_dir = self.window.project_dir
        chapter = self._current_chapter
        if not project_dir or chapter is None:
            self.status_label.setText("先打开一章")
            self._notify("warning", "还没有打开章节", "先在左上角选择章节并点「打开章节」")
            return False
        text = self.editor.toPlainText().strip()
        if not text:
            self.status_label.setText("正文为空，未保存")
            self._notify("warning", f"第 {chapter} 章正文为空", "没有内容可保存")
            return False
        try:
            payload = engine_bridge.save_draft(project_dir, chapter, text, kind=kind, note=note)
        except Exception as error:
            self.status_label.setText(f"保存失败：{type(error).__name__}: {error}")
            self._notify("danger", f"第 {chapter} 章保存失败",
                         f"{type(error).__name__}: {error}")
            return False
        self._audited_text = text
        self._dirty = False
        try:
            issues, error = engine_bridge.chapter_issues(project_dir, chapter)
        except Exception as exc:  # 审校失败不影响已保存的草稿
            issues, error = [], f"{type(exc).__name__}: {exc}"
        self._issues = issues
        self._populate_issues(issues)
        self._highlight_issues(self.editor.toPlainText(), issues)
        version = payload.get("version") or {}
        label = "修订" if kind == "revision" else "草稿"
        self.status_label.setText(
            f"第 {chapter} 章 · 已保存{label} {payload.get('words')} 字 → {payload.get('path')}"
            f"　·　版本 {version.get('id') or '—'}（{version.get('kind') or kind}）"
            + (f"　·　审校提示：{error}" if error else "")
        )
        self._notify(
            "warning" if error else "success",
            f"第 {chapter} 章{label}已保存（{payload.get('words')} 字）",
            f"路径：{payload.get('path')}　版本：{version.get('id') or '—'}"
            + (f"\n审校提示：{error}" if error else ""),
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
            item.setData(Qt.UserRole + 1, issue)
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

    # ------------------------------------------------------------------ span 修订
    def apply_selected_revision(self) -> bool:
        project_dir = self.window.project_dir
        chapter = self._current_chapter
        item = self.issue_list.currentItem()
        if not project_dir or chapter is None:
            self.status_label.setText("先打开一章")
            self._notify("warning", "还没有打开章节", "先打开一章再应用修订")
            return False
        if item is None:
            self.status_label.setText("先在右侧选中一条问题")
            self._notify("warning", "没有选中问题", "在右侧问题列表选一条带位置的条目")
            return False
        issue = item.data(Qt.UserRole + 1) or {}
        span = issue.get("span")
        if not span or len(span) != 2:
            self.status_label.setText("这条问题没有 span，无法自动替换；可直接编辑正文后保存草稿。")
            self._notify("warning", "这条问题无法自动替换",
                         "它没有定位片段；直接改正文再保存草稿即可")
            return False
        current = self.editor.toPlainText()
        if current != self._audited_text:
            self.status_label.setText("正文已改动，先保存草稿并重新审校，再应用修订建议。")
            self._notify("warning", "正文已改动，先保存草稿",
                         "应用修订需要正文与审校时一致")
            return False
        start, end = int(span[0]), int(span[1])
        evidence = current[start:end] if 0 <= start < end <= len(current) else ""
        replacement, accepted = QInputDialog.getMultiLineText(
            self,
            "应用修订建议",
            f"{issue.get('code') or 'issue'}：{issue.get('message') or ''}\n原文：{evidence}",
            str(issue.get("suggestion") or ""),
        )
        if not accepted:
            return False
        new_text, replaced = apply_span_revision(current, [start, end], replacement)
        if not replaced:
            self.status_label.setText("替换未生效（span 越界或内容未变化）。")
            self._notify("warning", "替换未生效", "span 越界，或新内容与原内容相同")
            return False
        self.editor.setPlainText(new_text)
        self.status_label.setText(
            f"已替换第 {chapter} 章第 {int(issue.get('paragraph') or 0) + 1} 段的问题片段，正在保存修订…"
        )
        return self._persist("revision", f"应用修订：{issue.get('code') or 'issue'}")

    # ------------------------------------------------------------------ 流式生成
    def start_generation(self) -> bool:
        project_dir = self.window.project_dir
        chapter = self._current_chapter
        if not project_dir or chapter is None:
            self.status_label.setText("先打开一章，再开始生成")
            self._notify("warning", "还没有打开章节", "先打开一章，再点「生成」")
            return False
        if self._worker is not None and self._worker.isRunning():
            return False
        try:
            plan = engine_bridge.plan_for(project_dir, chapter)
        except Exception as error:
            self.status_label.setText(f"读取章表失败：{type(error).__name__}: {error}")
            self._notify("danger", f"第 {chapter} 章读取章表失败",
                         f"{type(error).__name__}: {error}")
            return False

        self.editor.clear()
        self._stream_text = ""
        self._issues = []
        self._audited_text = ""
        self._populate_issues([])
        self._set_busy(True)

        role = user_config.find_role(self.window.user_config, "writer")
        if str(role.get("provider") or "mock") == "mock":
            worker = engine_bridge.MockStreamWorker(plan)
            self.status_label.setText(f"第 {chapter} 章 · mock 流式生成中…（占位，不发真实请求）")
            self._notify("info", f"第 {chapter} 章：Mock 占位流式中",
                         "Mock 不会调用真实模型，生成的是占位文本")
        else:
            roles = user_config.engine_roles_config(self.window.user_config)
            worker = engine_bridge.RealStreamWorker(project_dir, chapter, roles=roles)
            self.status_label.setText(
                f"第 {chapter} 章 · 真实流式生成中…（{role.get('provider')}/{role.get('model') or '默认模型'}）"
            )
            self._notify("info", f"第 {chapter} 章：开始真实流式生成",
                         f"{role.get('provider')} / {role.get('model') or '默认模型'}")
        worker.chunk.connect(self._on_chunk)
        worker.finished_text.connect(self._on_stream_finished)
        failed = getattr(worker, "failed", None)
        if failed is not None:
            failed.connect(self._on_stream_failed)
        stats = getattr(worker, "stats", None)
        if stats is not None:
            stats.connect(self._on_stream_stats)
        self._worker = worker
        worker.start()
        return True

    def _on_chunk(self, piece: str) -> None:
        self._stream_text += piece
        cursor = self.editor.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.insertText(piece)
        self.editor.setTextCursor(cursor)

    def _on_stream_failed(self, message: str, text: str) -> None:
        """失败是唯一终态：在这里收尾，不能再被 finished_text 覆盖成「生成完成」。"""
        self._worker = None
        self._set_busy(False)
        chapter = self._current_chapter
        saved_path = ""
        if text.strip() and chapter is not None and self.window.project_dir:
            saved_path = engine_bridge.save_partial(self.window.project_dir, chapter, text)
        words = count_cjk_words(text)
        self.status_label.setText(
            f"第 {chapter} 章 · 流式生成失败：{message}"
            + (f"　·　已保留 {words} 字 → {saved_path}" if saved_path else "　·　没有已写内容可保留")
        )
        self._notify(
            "danger", f"第 {chapter} 章流式生成失败", message +
            (f"\n已写 {words} 字保留到 {saved_path}" if saved_path else "\n没有已写内容"),
        )
        self._issues = []
        self._audited_text = ""
        self._populate_issues([])

    def _on_stream_stats(self, payload: Dict[str, Any]) -> None:
        self._last_stats = dict(payload or {})

    def _on_stream_finished(self, text: str, stopped: bool) -> None:
        self._worker = None
        self._set_busy(False)
        chapter = self._current_chapter
        saved_path = ""
        if text.strip() and chapter is not None and self.window.project_dir:
            saved_path = engine_bridge.save_partial(self.window.project_dir, chapter, text)
        words = count_cjk_words(text)
        prefix = "已停止" if stopped else "生成完成"
        self.status_label.setText(
            f"第 {chapter} 章 · {prefix}，保留 {words} 字"
            + (f" → {saved_path}" if saved_path else "（没有内容可保存）")
            + "　·　要定稿请回章表重跑本章或走引擎 commit"
        )
        self._notify(
            "warning" if stopped else "success",
            f"第 {chapter} 章{prefix}，保留 {words} 字",
            (f"已写内容：{saved_path}\n" if saved_path else "")
            + "要定稿请回章表重跑本章，或走引擎 commit（写作台不直接写终稿）",
        )
        self._issues = []
        self._audited_text = text
        self._populate_issues([])

    def stop_generation(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.request_stop()
            self.status_label.setText("正在停止：保留已写内容…")
            self.stop_btn.setEnabled(False)
            self._notify("info", "正在停止流式生成", "已写内容会保留到 drafts/NNNN.partial.md")

    def shutdown(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.request_stop()
            self._worker.wait(3000)
