# desktop/theme.py
# -*- coding: utf-8 -*-
"""深浅色主题：Fusion 调色板 + 少量 QSS，保证两套主题下文字对比度一致。"""

from __future__ import annotations

from typing import Dict

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

THEMES: Dict[str, Dict[str, str]] = {
    "dark": {
        "bg": "#17191d",
        "panel": "#202329",
        "panel_alt": "#262a31",
        "text": "#e8eaed",
        "muted": "#9aa0a6",
        "accent": "#5b8def",
        "accent_text": "#ffffff",
        "border": "#333841",
        "highlight": "#3a4a6b",
        "warn": "#e0a03a",
        "bad": "#e06c75",
        "good": "#7bc47f",
    },
    "light": {
        "bg": "#f6f7f9",
        "panel": "#ffffff",
        "panel_alt": "#eef0f3",
        "text": "#1f2328",
        "muted": "#5f6670",
        "accent": "#2f6fed",
        "accent_text": "#ffffff",
        "border": "#d8dce2",
        "highlight": "#dce7ff",
        "warn": "#a86a00",
        "bad": "#c0392b",
        "good": "#2e7d32",
    },
}


def colors(mode: str) -> Dict[str, str]:
    return THEMES.get(mode, THEMES["dark"])


def apply_theme(app: QApplication, mode: str) -> Dict[str, str]:
    palette_colors = colors(mode)
    app.setStyle("Fusion")

    palette = QPalette()
    palette.setColor(QPalette.Window, QColor(palette_colors["bg"]))
    palette.setColor(QPalette.WindowText, QColor(palette_colors["text"]))
    palette.setColor(QPalette.Base, QColor(palette_colors["panel"]))
    palette.setColor(QPalette.AlternateBase, QColor(palette_colors["panel_alt"]))
    palette.setColor(QPalette.Text, QColor(palette_colors["text"]))
    palette.setColor(QPalette.PlaceholderText, QColor(palette_colors["muted"]))
    palette.setColor(QPalette.Button, QColor(palette_colors["panel"]))
    palette.setColor(QPalette.ButtonText, QColor(palette_colors["text"]))
    palette.setColor(QPalette.Highlight, QColor(palette_colors["accent"]))
    palette.setColor(QPalette.HighlightedText, QColor(palette_colors["accent_text"]))
    palette.setColor(QPalette.ToolTipBase, QColor(palette_colors["panel"]))
    palette.setColor(QPalette.ToolTipText, QColor(palette_colors["text"]))
    app.setPalette(palette)
    app.setStyleSheet(_stylesheet(palette_colors))
    return palette_colors


def _stylesheet(c: Dict[str, str]) -> str:
    return """
    QWidget {
        font-size: 14px;
        color: %(text)s;
    }
    QMainWindow, QDialog {
        background: %(bg)s;
    }
    QWidget#nav {
        background: %(panel)s;
        border-right: 1px solid %(border)s;
    }
    QLabel#brand {
        font-size: 20px;
        font-weight: 700;
        padding: 18px 16px 6px 16px;
    }
    QLabel#brandSub {
        color: %(muted)s;
        padding: 0 16px 12px 16px;
        font-size: 12px;
    }
    QLabel#pageTitle {
        font-size: 24px;
        font-weight: 700;
    }
    QLabel#muted {
        color: %(muted)s;
    }
    QLabel#statValue {
        font-size: 20px;
        font-weight: 700;
    }
    QLabel#pathLabel {
        color: %(muted)s;
        font-size: 12px;
    }
    QListWidget#nav {
        background: transparent;
        border: none;
        outline: none;
        padding: 6px 8px;
    }
    QListWidget#nav::item {
        padding: 10px 12px;
        border-radius: 8px;
        color: %(text)s;
    }
    QListWidget#nav::item:selected {
        background: %(accent)s;
        color: %(accent_text)s;
    }
    QListWidget#nav::item:hover {
        background: %(panel_alt)s;
    }
    QFrame#card {
        background: %(panel)s;
        border: 1px solid %(border)s;
        border-radius: 10px;
    }
    QPushButton {
        background: %(panel_alt)s;
        border: 1px solid %(border)s;
        border-radius: 7px;
        padding: 7px 14px;
    }
    QPushButton:hover {
        border-color: %(accent)s;
    }
    QPushButton:disabled {
        color: %(muted)s;
    }
    QPushButton#primary {
        background: %(accent)s;
        color: %(accent_text)s;
        border: none;
        font-weight: 600;
    }
    QPushButton#primary:disabled {
        background: %(panel_alt)s;
        color: %(muted)s;
    }
    QPushButton#danger {
        color: %(bad)s;
    }
    QLineEdit, QComboBox, QTextEdit, QPlainTextEdit, QTableView {
        background: %(panel)s;
        border: 1px solid %(border)s;
        border-radius: 7px;
        selection-background-color: %(highlight)s;
        selection-color: %(text)s;
    }
    QLineEdit, QComboBox {
        padding: 6px 8px;
    }
    QTextEdit, QPlainTextEdit {
        padding: 10px;
        font-size: 15px;
    }
    QTableView {
        gridline-color: %(border)s;
    }
    QHeaderView::section {
        background: %(panel_alt)s;
        border: none;
        border-bottom: 1px solid %(border)s;
        padding: 8px;
        font-weight: 600;
    }
    QListWidget {
        background: %(panel)s;
        border: 1px solid %(border)s;
        border-radius: 7px;
        outline: none;
    }
    QListWidget::item {
        padding: 6px 8px;
    }
    QSplitter::handle {
        background: %(border)s;
        width: 1px;
    }
    QStatusBar {
        color: %(muted)s;
    }
    QFrame#statusBanner, QFrame#probeResult {
        background: %(panel_alt)s;
        border: 1px solid %(border)s;
        border-left: 4px solid %(accent)s;
        border-radius: 8px;
    }
    QFrame#statusBanner[kind="success"], QFrame#probeResult[kind="success"] {
        border-left: 4px solid %(good)s;
    }
    QFrame#statusBanner[kind="warning"], QFrame#probeResult[kind="warning"] {
        border-left: 4px solid %(warn)s;
    }
    QFrame#statusBanner[kind="danger"], QFrame#probeResult[kind="danger"] {
        border-left: 4px solid %(bad)s;
    }
    QLabel#bannerTitle, QLabel#probeTitle {
        font-weight: 700;
    }
    QLabel#bannerDetail, QLabel#probeDetail {
        color: %(text)s;
    }
    QLabel#bannerFailure {
        color: %(bad)s;
    }
    QTextEdit#bannerDetails, QTextEdit#probeJson {
        background: %(panel)s;
        border: 1px solid %(border)s;
        font-size: 12px;
    }
    QPushButton#link {
        background: transparent;
        border: none;
        color: %(accent)s;
        padding: 2px 6px;
    }
    QPushButton#link:hover {
        text-decoration: underline;
    }
    QLineEdit[invalid="true"], QComboBox[invalid="true"] {
        border: 1px solid %(bad)s;
    }
    QLabel#fieldError {
        color: %(bad)s;
    }
    QLabel#demoBanner {
        background: %(panel_alt)s;
        border: 1px solid %(border)s;
        border-left: 4px solid %(warn)s;
        border-radius: 8px;
        padding: 8px 12px;
        font-weight: 600;
    }
    """ % c
