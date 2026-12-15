# desktop/pages/chapters.py
# -*- coding: utf-8 -*-
"""章表：100+ 章表格、颜色状态列、单章重跑、批量上限 3 章、失败单章重试。

v0.7.0：每行状态用颜色标签（待生成 / 生成中 / 成功 / 失败 / 需复核），
失败行悬停显示原因；批量结束给「成功几章、失败几章、原因」汇总。
"""

from __future__ import annotations

from typing import Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from ..services import engine_bridge, user_config
from ..widgets import page_header

# 状态 → (展示标签, 主题颜色键)
STATUS_META = {
    "pending": ("待生成", "muted"),
    "planned": ("待生成", "muted"),
    "drafted": ("生成中", "warn"),
    "audited": ("生成中", "warn"),
    "running": ("生成中", "accent"),
    "committed": ("成功", "good"),
    "needs_review": ("需复核", "warn"),
    "degraded": ("失败", "bad"),
    "failed": ("失败", "bad"),
}
STATUS_LABELS = {key: label for key, (label, _color) in STATUS_META.items()}


class ChaptersPage(QWidget):
    def __init__(self, window) -> None:
        super().__init__()
        self.window = window
        self._worker: engine_bridge.RunChaptersWorker | None = None
        self.failed: List[int] = []
        self.last_error = ""
        self.last_degraded = ""
        self._running: set = set()
        self._recent_success: set = set()
        self.failure_reasons: Dict[int, str] = {}
        self.row_notes: Dict[int, str] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)
        layout.addWidget(page_header(
            "章表",
            "支持 100+ 章；批量重跑上限 3 章，单章失败不影响其余章，可在失败后单独重试。",
        ))

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.clicked.connect(self.refresh)
        self.run_btn = QPushButton("重跑选中（≤3 章）")
        self.run_btn.setObjectName("primary")
        self.run_btn.clicked.connect(lambda: self.request_rerun())
        self.retry_btn = QPushButton("重试失败章")
        self.retry_btn.setEnabled(False)
        self.retry_btn.clicked.connect(self.retry_failed)
        controls.addWidget(self.refresh_btn)
        controls.addWidget(self.run_btn)
        controls.addWidget(self.retry_btn)
        controls.addStretch(1)
        layout.addLayout(controls)

        self.status_label = QLabel("尚未打开项目")
        self.status_label.setObjectName("muted")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.model = QStandardItemModel(0, 5, self)
        self.model.setHorizontalHeaderLabels(["章号", "标题", "状态", "字数", "目标"])
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.table.selectionModel().selectionChanged.connect(self._update_buttons)
        layout.addWidget(self.table, 1)

        self.window.project_opened.connect(self.refresh)
        self._update_buttons()

    # ------------------------------------------------------------------ 表格
    def _colors(self) -> Dict[str, str]:
        return theme.colors(getattr(self.window, "theme_mode", "dark"))

    def _state_for(self, chapter: int, raw: str) -> str:
        if chapter in self._running:
            return "running"
        if chapter in self._recent_success:
            return "committed"
        if chapter in self.failed and raw != "committed":
            return "failed"
        return raw

    def refresh(self) -> None:
        self.model.removeRows(0, self.model.rowCount())
        project_dir = self.window.project_dir
        if not project_dir:
            self.status_label.setText("尚未打开项目")
            self._update_buttons()
            return
        try:
            snapshot = engine_bridge.project_snapshot(project_dir)
        except Exception as error:
            self.status_label.setText(f"读取章表失败：{type(error).__name__}: {error}")
            return
        colors = self._colors()
        for row in snapshot["chapters"]:
            chapter = int(row["chapter"])
            state = self._state_for(chapter, str(row["status"]))
            label, color_key = STATUS_META.get(state, (state, "text"))
            chapter_item = QStandardItem(str(chapter))
            chapter_item.setData(chapter, Qt.UserRole)
            title_item = QStandardItem(row["title"] or "")
            status_item = QStandardItem(label)
            status_item.setData(state, Qt.UserRole)
            status_item.setForeground(QBrush(QColor(colors.get(color_key, colors["text"]))))
            words_item = QStandardItem(str(row["words"]))
            target_item = QStandardItem(str(row["target"]) if row["target"] else "—")
            reason = self.failure_reasons.get(chapter)
            if reason:
                for item in (chapter_item, title_item, status_item):
                    item.setToolTip(reason)
            items = [chapter_item, title_item, status_item, words_item, target_item]
            for item in items:
                item.setEditable(False)
            self.model.appendRow(items)
        self.status_label.setText(
            f"{snapshot['committed']} / {snapshot['total']} 章已提交　·　"
            f"批量重跑上限 {engine_bridge.BATCH_LIMIT} 章"
        )
        self._update_buttons()

    def selected_chapters(self) -> List[int]:
        chapters: List[int] = []
        for index in self.table.selectionModel().selectedRows():
            item = self.model.item(index.row(), 0)
            if item is not None:
                chapters.append(int(item.data(Qt.UserRole)))
        return chapters

    def batch_allowed(self, chapters: List[int]) -> tuple:
        ok, message = engine_bridge.batch_allowed(chapters)
        if not ok:
            self.last_error = message
        return ok, message

    def _update_buttons(self) -> None:
        running = self._worker is not None and self._worker.isRunning()
        selected = len(self.selected_chapters())
        self.run_btn.setEnabled(bool(self.window.project_dir) and not running)
        self.run_btn.setText(f"重跑选中（{selected}/{engine_bridge.BATCH_LIMIT}）" if selected
                             else "重跑选中（≤3 章）")
        self.retry_btn.setEnabled(bool(self.failed) and not running)

    # ------------------------------------------------------------------ 重跑
    def request_rerun(self, chapters: Optional[List[int]] = None, *, confirm: bool = True) -> bool:
        if self._worker is not None and self._worker.isRunning():
            self.last_error = "已有批量任务在运行"
            return False
        project_dir = self.window.project_dir
        if not project_dir:
            self.last_error = "尚未打开项目"
            return False
        targets = list(chapters if chapters is not None else self.selected_chapters())
        ok, message = self.batch_allowed(targets)
        if not ok:
            if confirm:
                QMessageBox.warning(self, "批量重跑受限", message)
            return False
        self.last_error = ""
        self.last_degraded = ""
        self.failed = []
        self.failure_reasons = {}
        self.row_notes = {}
        self._recent_success = set()
        self._running = set(int(chapter) for chapter in targets)
        self.run_btn.setEnabled(False)
        self.retry_btn.setEnabled(False)
        self.refresh()
        self.status_label.setText(f"正在重跑第 {', '.join(str(ch) for ch in targets)} 章…")
        self._notify("info", f"开始重跑 {len(targets)} 章",
                     f"第 {', '.join(str(ch) for ch in targets)} 章　·　状态列会实时更新",
                     source="章表")

        config = self.window.user_config
        offline = user_config.is_offline(config)
        provider = engine_bridge.default_provider(project_dir) if offline else None
        roles = None if offline else user_config.engine_roles_config(config)

        worker = engine_bridge.RunChaptersWorker(
            project_dir, targets, provider=provider, roles=roles,
            retrieval=user_config.retrieval_overrides(config),
        )
        worker.chapter_done.connect(self._on_chapter_done)
        worker.finished_all.connect(self._on_finished)
        self._worker = worker
        worker.start()
        return True

    def retry_failed(self) -> bool:
        if not self.failed:
            return False
        return self.request_rerun(list(self.failed), confirm=False)

    def _row_of(self, chapter: int) -> int:
        for row in range(self.model.rowCount()):
            item = self.model.item(row, 0)
            if item is not None and int(item.data(Qt.UserRole)) == int(chapter):
                return row
        return -1

    def _paint_row(self, chapter: int, state: str, message: str = "") -> None:
        row = self._row_of(chapter)
        if row < 0:
            return
        label, color_key = STATUS_META.get(state, (state, "text"))
        colors = self._colors()
        item = self.model.item(row, 2)
        item.setText(label)
        item.setData(state, Qt.UserRole)
        item.setForeground(QBrush(QColor(colors.get(color_key, colors["text"]))))
        if message:
            for column in (0, 1, 2):
                self.model.item(row, column).setToolTip(message)

    def _on_chapter_done(self, chapter: int, ok: bool, message: str) -> None:
        state = "committed" if ok else "failed"
        self._running.discard(int(chapter))
        if ok:
            self._recent_success.add(int(chapter))
        else:
            self._recent_success.discard(int(chapter))
        if not ok and message:
            self.failure_reasons[int(chapter)] = message
        if message:
            self.row_notes[int(chapter)] = message
        self._paint_row(int(chapter), state, message)
        if message:
            self.status_label.setText(f"第 {chapter} 章：{'完成' if ok else '失败'} · {message}")
        else:
            self.status_label.setText(f"第 {chapter} 章：{'完成' if ok else '失败'}")
        # 本轮结束会刷新状态栏，这里把检索等降级原因留到最后一起显示
        if message and "降级" in message:
            self.last_degraded = f"第 {chapter} 章 {message}"
        elif not ok and message:
            self.last_degraded = f"第 {chapter} 章失败：{message}"
        self._notify(
            "success" if ok else "danger",
            f"第 {chapter} 章{'已提交' if ok else '生成失败'}",
            message,
            source="章表",
        )

    def _on_finished(self, summary: Dict[str, object]) -> None:
        self._worker = None
        self._running = set()
        self.failed = [int(ch) for ch in (summary.get("failed") or [])]
        self.refresh()
        failed = summary.get("failed") or []
        committed = int(summary.get("committed") or 0)
        total = int(summary.get("total") or 0)
        self.status_label.setText(
            f"本轮完成 {committed}/{total} 章"
            + (f"；失败章：{', '.join(str(ch) for ch in failed)}（可点「重试失败章」）" if failed else "")
            + (f"　·　{self.last_degraded}" if self.last_degraded else "")
        )
        if failed:
            reasons = "；".join(
                f"第 {chapter} 章：{self.failure_reasons.get(int(chapter)) or '未返回原因'}"
                for chapter in failed[:3]
            )
            self._notify(
                "danger",
                f"批量结束：成功 {committed} 章，失败 {len(failed)} 章",
                f"失败章：{', '.join(str(ch) for ch in failed)}\n原因：{reasons}"
                + (f"\n降级：{self.last_degraded}" if self.last_degraded else ""),
                source="章表",
            )
        else:
            self._notify(
                "success" if committed == total else "warning",
                f"批量结束：成功 {committed}/{total} 章",
                self.last_degraded or "全部章节已提交",
                source="章表",
            )
        self._update_buttons()

    def _notify(self, kind: str, title: str, detail: str = "", *, source: str = "") -> None:
        banner = getattr(self.window, "banner", None)
        if banner is not None:
            banner.show_status(kind, title, detail, source=source)

    def shutdown(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(5000)
