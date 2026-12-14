# desktop/pages/wizard.py
# -*- coding: utf-8 -*-
"""向导：六阶段产物浏览 / 编辑 / 单步重跑 / 确认点。"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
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

from ainovel.store.project import ProjectStore

from ..services import engine_bridge, user_config, wizard_bridge
from ..widgets import page_header


class WizardPage(QWidget):
    def __init__(self, window) -> None:
        super().__init__()
        self.window = window
        self.current_stage = wizard_bridge.STAGE_IDS[0]
        self._rows: Dict[str, Dict[str, Any]] = {}
        self._worker: Optional[wizard_bridge.StageWorker] = None
        self.last_result: Dict[str, Any] = {}
        self.last_error = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)
        layout.addWidget(page_header(
            "向导",
            "种子 → 梗概 → 人物 → 世界观 → 分卷详纲 → 章表；每步产物可编辑、可单步重跑，"
            "确认后进入下一步。生成全部由 ainovel.engine.stages 完成。",
        ))

        splitter = QSplitter()
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(6)
        left_title = QLabel("六阶段")
        left_title.setObjectName("muted")
        self.stage_list = QListWidget()
        self.stage_list.currentRowChanged.connect(self._on_row_changed)
        left_layout.addWidget(left_title)
        left_layout.addWidget(self.stage_list, 1)
        splitter.addWidget(left)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(8)
        self.title_label = QLabel("选择阶段")
        self.title_label.setObjectName("statValue")
        self.hint_label = QLabel("")
        self.hint_label.setObjectName("muted")
        self.meta_label = QLabel("尚未打开项目")
        self.meta_label.setObjectName("muted")
        self.meta_label.setWordWrap(True)
        self.editor = QPlainTextEdit()
        self.editor.setPlaceholderText("该阶段产物 JSON；可直接编辑后点「保存修改」。")
        self.editor.setFont(QFont("Menlo", 11))
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.save_btn = QPushButton("保存修改")
        self.save_btn.clicked.connect(self.save_editor)
        self.run_btn = QPushButton("运行本阶段")
        self.run_btn.clicked.connect(lambda: self.start_stage(force=False))
        self.rerun_btn = QPushButton("重跑本阶段")
        self.rerun_btn.setObjectName("primary")
        self.rerun_btn.clicked.connect(lambda: self.start_stage(force=True))
        self.confirm_btn = QPushButton("确认并下一步 →")
        self.confirm_btn.clicked.connect(self.confirm_and_next)
        for button in (self.save_btn, self.run_btn, self.rerun_btn, self.confirm_btn):
            buttons.addWidget(button)
        buttons.addStretch(1)
        self.message = QLabel("")
        self.message.setObjectName("muted")
        self.message.setWordWrap(True)
        right_layout.addWidget(self.title_label)
        right_layout.addWidget(self.hint_label)
        right_layout.addWidget(self.meta_label)
        right_layout.addWidget(self.editor, 1)
        right_layout.addLayout(buttons)
        right_layout.addWidget(self.message)
        splitter.addWidget(right)
        splitter.setSizes([230, 900])
        layout.addWidget(splitter, 1)

        self.window.project_opened.connect(self.refresh)

    # ------------------------------------------------------------------ 刷新
    def refresh(self) -> None:
        project_dir = self.window.project_dir
        self.stage_list.blockSignals(True)
        self.stage_list.clear()
        if not project_dir:
            self.stage_list.blockSignals(False)
            self.meta_label.setText("尚未打开项目")
            self.editor.clear()
            return
        try:
            self._rows = wizard_bridge.stage_rows(project_dir)
        except Exception as error:
            self.stage_list.blockSignals(False)
            self.meta_label.setText(f"读取阶段状态失败：{type(error).__name__}: {error}")
            return
        for index, stage in enumerate(wizard_bridge.STAGE_IDS, start=1):
            row = self._rows.get(stage) or {}
            if row.get("confirmed"):
                badge = "已确认"
            elif row.get("exists"):
                badge = f"已生成 · {row.get('source') or 'existing'}"
            else:
                badge = "待生成"
            item = QListWidgetItem(f"{index}. {row.get('label') or stage}　[{badge}]")
            item.setData(0x0100, stage)
            self.stage_list.addItem(item)
        self.stage_list.blockSignals(False)
        index = wizard_bridge.STAGE_IDS.index(self.current_stage)
        self.stage_list.setCurrentRow(index)
        self._load_current()

    def select_stage(self, stage: str) -> bool:
        if stage not in wizard_bridge.STAGE_IDS:
            return False
        self.current_stage = stage
        index = wizard_bridge.STAGE_IDS.index(stage)
        if self.stage_list.currentRow() != index:
            self.stage_list.setCurrentRow(index)
        else:
            self._load_current()
        return True

    def _on_row_changed(self, row: int) -> None:
        if 0 <= row < len(wizard_bridge.STAGE_IDS):
            self.current_stage = wizard_bridge.STAGE_IDS[row]
            self._load_current()

    def _load_current(self) -> None:
        stage = self.current_stage
        row = self._rows.get(stage) or {}
        self.title_label.setText(f"{row.get('label') or stage}（{stage}）")
        self.hint_label.setText(row.get("hint") or "")
        meta = []
        if row.get("updated_at"):
            meta.append(f"更新：{row['updated_at']}")
        if row.get("source"):
            meta.append(f"来源：{row['source']}")
        if row.get("degraded"):
            meta.append("降级：" + ", ".join(row["degraded"]))
        if row.get("confirmed"):
            meta.append("已确认")
        self.meta_label.setText("　·　".join(meta) or "该阶段还没有产物，点「运行本阶段」。")
        if not self.window.project_dir:
            self.editor.clear()
            return
        try:
            payload = wizard_bridge.load_artifact(self.window.project_dir, stage)
        except Exception as error:
            self.editor.setPlainText(f"// 读取失败：{type(error).__name__}: {error}")
            return
        if payload in ({}, []):
            self.editor.setPlainText("{\n  \n}")
        else:
            self.editor.setPlainText(json.dumps(payload, ensure_ascii=False, indent=2))
        self.confirm_btn.setEnabled(bool(row.get("exists")))

    # ------------------------------------------------------------------ 编辑 / 确认
    def save_editor(self) -> bool:
        project_dir = self.window.project_dir
        if not project_dir:
            self.message.setText("先打开项目")
            return False
        try:
            payload = json.loads(self.editor.toPlainText())
        except json.JSONDecodeError as error:
            self.message.setText(f"JSON 解析失败：第 {error.lineno} 行 {error.msg}")
            return False
        try:
            path = wizard_bridge.save_artifact(project_dir, self.current_stage, payload)
        except Exception as error:
            self.message.setText(f"保存失败：{type(error).__name__}: {error}")
            return False
        self.message.setText(f"已保存到 {path}")
        self.refresh()
        return True

    def confirm_and_next(self) -> bool:
        project_dir = self.window.project_dir
        if not project_dir:
            return False
        stage = self.current_stage
        row = self._rows.get(stage) or {}
        if not row.get("exists"):
            self.message.setText("该阶段还没有产物，先运行或保存。")
            return False
        confirmed = wizard_bridge.confirm_stage(project_dir, stage)
        self.message.setText(f"已确认：{stage}（共 {len(confirmed)} 步）")
        self._rows = wizard_bridge.stage_rows(project_dir)
        index = wizard_bridge.STAGE_IDS.index(stage)
        if index + 1 < len(wizard_bridge.STAGE_IDS):
            next_stage = wizard_bridge.STAGE_IDS[index + 1]
        else:
            next_stage = stage
            self.message.setText("六阶段已全部确认；可以回章表开始写正文。")
        self.current_stage = next_stage
        self.refresh()
        return True

    # ------------------------------------------------------------------ 运行
    def start_stage(self, force: bool = False, stage: Optional[str] = None) -> bool:
        project_dir = self.window.project_dir
        if not project_dir:
            self.message.setText("先打开项目")
            return False
        if self._worker is not None and self._worker.isRunning():
            self.message.setText("上一阶段还在运行")
            return False
        stage = stage or self.current_stage
        store = ProjectStore(project_dir)
        plans = store.chapter_plans()
        words = int((plans.get(1) or {}).get("word_target") or 1200)
        config = self.window.user_config
        offline = user_config.is_offline(config)
        provider = engine_bridge.default_provider(project_dir) if offline else None
        roles = None if offline else user_config.engine_roles_config(config)

        self.run_btn.setEnabled(False)
        self.rerun_btn.setEnabled(False)
        self.save_btn.setEnabled(False)
        self.message.setText(f"正在{'重跑' if force else '运行'}「{stage}」…")
        worker = wizard_bridge.StageWorker(
            project_dir, stage, force=force, provider=provider, roles=roles,
            chapters=max(1, len(plans)), words_per_chapter=words,
        )
        worker.finished_stage.connect(self._on_stage_done)
        worker.failed.connect(self._on_stage_failed)
        self._worker = worker
        worker.start()
        return True

    def _on_stage_done(self, result: Dict[str, Any]) -> None:
        self._worker = None
        self.last_result = dict(result or {})
        self.run_btn.setEnabled(True)
        self.rerun_btn.setEnabled(True)
        self.save_btn.setEnabled(True)
        reused = bool(result.get("reused"))
        source = result.get("source") or ""
        self.message.setText(
            f"「{result.get('stage')}」{'复用已有产物' if reused else '完成'} · 来源 {source}"
            + (f" · 降级 {', '.join(result.get('degraded') or [])}" if result.get("degraded") else "")
        )
        self.refresh()

    def _on_stage_failed(self, message: str) -> None:
        self._worker = None
        self.last_error = message
        self.run_btn.setEnabled(True)
        self.rerun_btn.setEnabled(True)
        self.save_btn.setEnabled(True)
        self.message.setText(f"阶段失败：{message}")

    def shutdown(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.wait(2000)
