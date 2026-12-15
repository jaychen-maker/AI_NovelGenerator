# desktop/widgets.py
# -*- coding: utf-8 -*-
"""小型通用控件：页头、卡片、统计块、常驻状态横幅。样式全部走 theme 的 QSS。"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

KINDS = ("info", "success", "warning", "danger")


def page_header(title: str, subtitle: str = "") -> QWidget:
    box = QWidget()
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(4)
    title_label = QLabel(title)
    title_label.setObjectName("pageTitle")
    layout.addWidget(title_label)
    if subtitle:
        subtitle_label = QLabel(subtitle)
        subtitle_label.setObjectName("muted")
        subtitle_label.setWordWrap(True)
        layout.addWidget(subtitle_label)
    return box


def card() -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName("card")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(16, 14, 16, 14)
    layout.setSpacing(8)
    return frame, layout


def stat_block(label: str, value: str = "—") -> tuple[QWidget, QLabel]:
    box = QWidget()
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(2)
    value_label = QLabel(value)
    value_label.setObjectName("statValue")
    caption = QLabel(label)
    caption.setObjectName("muted")
    layout.addWidget(value_label)
    layout.addWidget(caption)
    return box, value_label


def button_row(*buttons: QWidget) -> QHBoxLayout:
    layout = QHBoxLayout()
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    for button in buttons:
        layout.addWidget(button)
    layout.addStretch(1)
    return layout


class StatusBanner(QFrame):
    """常驻状态横幅：当前状态 + 最近一次失败 + 可展开详情。

    约定：
    - 当前状态可以被后续消息覆盖，但「最近一次失败」会保留到显式清除；
    - 每条消息带时间戳并进入历史，点「详情」可看完整记录；
    - 生成开始/成功/失败/降级都用它，避免失败信息一闪而过或被覆盖。
    """

    MAX_HISTORY = 40

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("statusBanner")
        self.setProperty("kind", "info")
        self.history: List[Dict[str, str]] = []
        self.last_failure: Optional[Dict[str, str]] = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(4)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.title_label = QLabel("就绪")
        self.title_label.setObjectName("bannerTitle")
        self.title_label.setWordWrap(True)
        self.time_label = QLabel("")
        self.time_label.setObjectName("muted")
        self.detail_btn = QPushButton("详情")
        self.detail_btn.setObjectName("link")
        self.detail_btn.setCheckable(True)
        self.detail_btn.toggled.connect(self._toggle_detail)
        self.clear_btn = QPushButton("清除")
        self.clear_btn.setObjectName("link")
        self.clear_btn.clicked.connect(self.clear)
        head.addWidget(self.title_label, 1)
        head.addWidget(self.time_label)
        head.addWidget(self.detail_btn)
        head.addWidget(self.clear_btn)
        layout.addLayout(head)

        self.detail_label = QLabel("")
        self.detail_label.setObjectName("bannerDetail")
        self.detail_label.setWordWrap(True)
        self.detail_label.setTextInteractionFlags(self.detail_label.textInteractionFlags())
        layout.addWidget(self.detail_label)

        self.failure_label = QLabel("")
        self.failure_label.setObjectName("bannerFailure")
        self.failure_label.setWordWrap(True)
        self.failure_label.hide()
        layout.addWidget(self.failure_label)

        self.details_box = QTextEdit()
        self.details_box.setReadOnly(True)
        self.details_box.setObjectName("bannerDetails")
        self.details_box.setMaximumHeight(150)
        self.details_box.hide()
        layout.addWidget(self.details_box)
        self._render()

    # ------------------------------------------------------------------ 对外
    def show_status(self, kind: str, title: str, detail: str = "", *,
                    source: str = "") -> None:
        kind = kind if kind in KINDS else "info"
        stamp = time.strftime("%H:%M:%S")
        entry = {"kind": kind, "title": str(title), "detail": str(detail or ""),
                 "source": str(source or ""), "time": stamp}
        self.history.append(entry)
        if len(self.history) > self.MAX_HISTORY:
            self.history = self.history[-self.MAX_HISTORY:]
        self.setProperty("kind", kind)
        self._repolish()
        self.title_label.setText(str(title))
        self.time_label.setText(f"{stamp}" + (f" · {source}" if source else ""))
        self.detail_label.setText(str(detail or ""))
        self.detail_label.setVisible(bool(detail))
        if kind == "danger":
            self.last_failure = entry
        self._render()

    def show_failure(self, title: str, detail: str = "", *, source: str = "") -> None:
        self.show_status("danger", title, detail, source=source)

    def clear(self) -> None:
        self.history = []
        self.last_failure = None
        self.setProperty("kind", "info")
        self._repolish()
        self.title_label.setText("就绪")
        self.time_label.setText("")
        self.detail_label.setText("")
        self.detail_label.hide()
        self.detail_btn.setChecked(False)
        self.details_box.hide()
        self._render()

    # ------------------------------------------------------------------ 内部
    def _render(self) -> None:
        if self.last_failure:
            title = self.last_failure.get("title") or ""
            when = self.last_failure.get("time") or ""
            self.failure_label.setText(f"最近一次失败（{when}）：{title}　点「详情」看完整信息")
            self.failure_label.show()
        else:
            self.failure_label.hide()
        self.details_box.setPlainText(self._details_text())

    def _details_text(self) -> str:
        lines: List[str] = []
        if self.last_failure:
            lines.append("== 最近一次失败 ==")
            lines.append(f"[{self.last_failure.get('time')}] {self.last_failure.get('title')}")
            if self.last_failure.get("detail"):
                lines.append(self.last_failure.get("detail") or "")
            lines.append("")
        if self.history:
            lines.append("== 状态历史 ==")
            for entry in reversed(self.history):
                line = f"[{entry.get('time')}] {entry.get('title')}"
                if entry.get("detail"):
                    line += "\n    " + str(entry.get("detail")).replace("\n", "\n    ")
                lines.append(line)
        return "\n".join(lines).strip()

    def _toggle_detail(self, checked: bool) -> None:
        self.details_box.setVisible(bool(checked))
        self.detail_btn.setText("收起" if checked else "详情")

    def _repolish(self) -> None:
        style = self.style()
        if style is not None:
            style.unpolish(self)
            style.polish(self)
        self.update()
