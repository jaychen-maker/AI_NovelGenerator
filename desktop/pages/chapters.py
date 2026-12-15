# desktop/pages/chapters.py
# -*- coding: utf-8 -*-
"""章表：100+ 章表格、状态列、单章重跑、批量上限 3 章、失败单章重试。"""

from __future__ import annotations

from typing import Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItem, QStandardItemModel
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

from ..services import engine_bridge, user_config
from ..widgets import page_header

STATUS_LABELS = {
    "committed": "已提交",
    "drafted": "草稿",
    "planned": "已规划",
    "needs_review": "待人工确认",
    "degraded": "账本降级",
    "pending": "待写",
}


class ChaptersPage(QWidget):
    def __init__(self, window) -> None:
        super().__init__()
        self.window = window
        self._worker: engine_bridge.RunChaptersWorker | None = None
        self.failed: List[int] = []
        self.last_error = ""
        self.last_degraded = ""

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
        for row in snapshot["chapters"]:
            chapter_item = QStandardItem(str(row["chapter"]))
            chapter_item.setData(row["chapter"], Qt.UserRole)
            status_item = QStandardItem(STATUS_LABELS.get(row["status"], row["status"]))
            status_item.setData(row["status"], Qt.UserRole)
            items = [
                chapter_item,
                QStandardItem(row["title"] or ""),
                status_item,
                QStandardItem(str(row["words"])),
                QStandardItem(str(row["target"]) if row["target"] else "—"),
            ]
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
        self.run_btn.setEnabled(False)
        self.retry_btn.setEnabled(False)
        self.status_label.setText(f"正在重跑第 {', '.join(str(ch) for ch in targets)} 章…")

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

    def _on_chapter_done(self, chapter: int, ok: bool, message: str) -> None:
        for row in range(self.model.rowCount()):
            item = self.model.item(row, 0)
            if item is not None and int(item.data(Qt.UserRole)) == int(chapter):
                self.model.item(row, 2).setText("已提交" if ok else "失败")
                break
        if message:
            self.status_label.setText(f"第 {chapter} 章：{'完成' if ok else '失败'} · {message}")
        else:
            self.status_label.setText(f"第 {chapter} 章：{'完成' if ok else '失败'}")
        # 本轮结束会刷新状态栏，这里把检索等降级原因留到最后一起显示
        if message and "降级" in message:
            self.last_degraded = f"第 {chapter} 章 {message}"
        elif not ok and message:
            self.last_degraded = f"第 {chapter} 章失败：{message}"

    def _on_finished(self, summary: Dict[str, object]) -> None:
        self._worker = None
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
        self._update_buttons()

    def shutdown(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(5000)
