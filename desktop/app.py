# desktop/app.py
# -*- coding: utf-8 -*-
"""PySide6 主窗口：左侧导航 + 页面栈 + 深浅色 + ⌘K 命令面板。

v0.3 只实现首页 / 章表 / 写作台；其余导航为占位页，接口已留。
所有项目数据与生成操作都通过 `desktop.services.engine_bridge` 调 `ainovel`。
"""

from __future__ import annotations

import os
import sys
from typing import Dict, List, Optional

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ainovel import api

from . import __version__, theme
from .command_palette import CommandPalette
from .pages.bible import BiblePage
from .pages.chapters import ChaptersPage
from .pages.health import HealthPage
from .pages.history import HistoryPage
from .pages.home import HomePage
from .pages.recap import RecapPage
from .pages.settings import SettingsPage
from .pages.wizard import WizardPage
from .pages.workspace import WorkspacePage
from .services import engine_bridge, user_config
from .widgets import StatusBanner

NAV_ITEMS = (
    ("home", "首页"),
    ("wizard", "向导"),
    ("bible", "设定库"),
    ("chapters", "章表"),
    ("workspace", "写作台"),
    ("recap", "前情回顾"),
    ("health", "体检中心"),
    ("history", "版本历史"),
    ("settings", "设置"),
)


class MainWindow(QMainWindow):
    project_opened = Signal(str)

    def __init__(self, app: Optional[QApplication] = None, *, theme_mode: str = "") -> None:
        super().__init__()
        self.app = app or QApplication.instance()
        self.project_dir: Optional[str] = None
        self.user_config = user_config.load()
        preferred = theme_mode or (self.user_config.get("ui") or {}).get("theme") or "dark"
        self.theme_mode = preferred if preferred in theme.THEMES else "dark"
        self.setWindowTitle(f"AINovel Desktop v{__version__}")
        self.resize(1360, 860)

        if self.app is not None:
            theme.apply_theme(self.app, self.theme_mode)

        central = QWidget()
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        nav_panel = QWidget()
        nav_panel.setObjectName("nav")
        nav_panel.setFixedWidth(224)
        nav_layout = QVBoxLayout(nav_panel)
        nav_layout.setContentsMargins(0, 0, 0, 12)
        nav_layout.setSpacing(6)

        brand = QLabel("AINovel")
        brand.setObjectName("brand")
        brand_sub = QLabel("长篇写作 · PySide6")
        brand_sub.setObjectName("brandSub")
        nav_layout.addWidget(brand)
        nav_layout.addWidget(brand_sub)

        self.nav_list = QListWidget()
        self.nav_list.setObjectName("nav")
        for key, label in NAV_ITEMS:
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, key)
            self.nav_list.addItem(item)
        self.nav_list.currentRowChanged.connect(self._on_nav_changed)
        nav_layout.addWidget(self.nav_list, 1)

        self.project_label = QLabel("未打开项目")
        self.project_label.setObjectName("pathLabel")
        self.project_label.setWordWrap(True)
        self.project_label.setContentsMargins(16, 0, 16, 0)

        self.theme_btn = QPushButton("切换深 / 浅色")
        self.theme_btn.clicked.connect(self.toggle_theme)
        self.palette_btn = QPushButton("⌘K 命令面板")
        self.palette_btn.clicked.connect(self.open_palette)
        for button in (self.theme_btn, self.palette_btn):
            button.setContentsMargins(0, 0, 0, 0)
        nav_layout.addWidget(self.project_label)
        nav_layout.addWidget(self.theme_btn)
        nav_layout.addWidget(self.palette_btn)

        self.stack = QStackedWidget()
        self.pages: Dict[str, QWidget] = {
            "home": HomePage(self),
            "wizard": WizardPage(self),
            "bible": BiblePage(self),
            "chapters": ChaptersPage(self),
            "workspace": WorkspacePage(self),
            "recap": RecapPage(self),
            "health": HealthPage(self),
            "history": HistoryPage(self),
            "settings": SettingsPage(self),
        }
        for key, _label in NAV_ITEMS:
            self.stack.addWidget(self.pages[key])

        root.addWidget(nav_panel)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        banner_holder = QWidget()
        banner_layout = QVBoxLayout(banner_holder)
        banner_layout.setContentsMargins(24, 16, 24, 0)
        banner_layout.setSpacing(0)
        self.banner = StatusBanner()
        banner_layout.addWidget(self.banner)
        right_layout.addWidget(banner_holder)
        right_layout.addWidget(self.stack, 1)
        root.addWidget(right, 1)
        self.setCentralWidget(central)

        self.chapters_page: ChaptersPage = self.pages["chapters"]  # type: ignore[assignment]
        self.workspace: WorkspacePage = self.pages["workspace"]  # type: ignore[assignment]
        self.wizard_page: WizardPage = self.pages["wizard"]  # type: ignore[assignment]
        self.bible_page: BiblePage = self.pages["bible"]  # type: ignore[assignment]
        self.settings_page: SettingsPage = self.pages["settings"]  # type: ignore[assignment]
        self.health_page: HealthPage = self.pages["health"]  # type: ignore[assignment]
        self.recap_page: RecapPage = self.pages["recap"]  # type: ignore[assignment]
        self.history_page: HistoryPage = self.pages["history"]  # type: ignore[assignment]

        self._shortcuts = []
        for sequence in ("Ctrl+K", "Meta+K"):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(self.open_palette)
            self._shortcuts.append(shortcut)

        self.nav_list.setCurrentRow(0)

    # ------------------------------------------------------------------ 导航
    def _on_nav_changed(self, index: int) -> None:
        if index < 0 or index >= self.stack.count():
            return
        self.stack.setCurrentIndex(index)
        page = self.stack.currentWidget()
        refresh = getattr(page, "refresh", None)
        if callable(refresh):
            refresh()

    def show_page(self, key: str) -> None:
        for index, (item_key, _label) in enumerate(NAV_ITEMS):
            if item_key == key:
                self.nav_list.setCurrentRow(index)
                return

    # ------------------------------------------------------------------ 项目
    def open_project(self, project_dir: str) -> bool:
        try:
            api.status(project_dir)
        except Exception as error:
            QMessageBox.critical(
                self, "无法打开项目",
                f"{project_dir}\n\n{type(error).__name__}: {error}",
            )
            return False
        self.project_dir = os.path.abspath(project_dir)
        self.project_label.setText(os.path.basename(self.project_dir) or self.project_dir)
        self.project_label.setToolTip(self.project_dir)
        self.project_opened.emit(self.project_dir)
        return True

    def open_project_dialog(self) -> Optional[str]:
        path = QFileDialog.getExistingDirectory(self, "选择项目目录（含 project.json）", os.getcwd())
        if not path:
            return None
        return path if self.open_project(path) else None

    def create_demo_project(self) -> Optional[str]:
        parent = QFileDialog.getExistingDirectory(self, "选择新建项目的父目录", os.getcwd())
        if not parent:
            return None
        target = os.path.join(parent, "ainovel-demo")
        exists = os.path.exists(os.path.join(target, "project.json"))
        force = False
        if exists:
            answer = QMessageBox.question(
                self, "目录已存在",
                f"{target} 已有项目，重建会覆盖项目配置（不动已有正文以外的用户文件）。继续吗？",
            )
            if answer != QMessageBox.Yes:
                return None
            force = True
        try:
            api.create_project(target, chapters=12, words_per_chapter=1200,
                               provider="mock", force=force)
        except Exception as error:
            QMessageBox.critical(self, "初始化失败", f"{type(error).__name__}: {error}")
            return None
        return target if self.open_project(target) else None

    def run_next_chapter(self) -> bool:
        if not self.project_dir:
            return False
        try:
            snapshot = engine_bridge.project_snapshot(self.project_dir)
        except Exception as error:
            QMessageBox.critical(self, "读取章表失败", f"{type(error).__name__}: {error}")
            return False
        pending = [row for row in snapshot["chapters"] if row["status"] != "committed"]
        if not pending:
            QMessageBox.information(self, "没有待写章", "全部章节都已提交。")
            return False
        self.show_page("chapters")
        return self.chapters_page.request_rerun([pending[0]["chapter"]], confirm=False)

    # ------------------------------------------------------------------ 主题 / 命令面板
    def persist_user_config(self) -> str:
        self.user_config.setdefault("ui", {})["theme"] = self.theme_mode
        return user_config.save(self.user_config)

    def toggle_theme(self) -> str:
        self.theme_mode = "light" if self.theme_mode == "dark" else "dark"
        self.user_config.setdefault("ui", {})["theme"] = self.theme_mode
        if self.app is not None:
            theme.apply_theme(self.app, self.theme_mode)
        self.workspace.refresh_highlights()
        return self.theme_mode

    def build_commands(self) -> List[tuple]:
        commands: List[tuple] = []
        for key, label in NAV_ITEMS:
            commands.append((f"前往：{label}", "导航", lambda k=key: self.show_page(k)))
        commands.extend([
            ("打开项目…", "项目", self.open_project_dialog),
            ("新建 demo 项目", "项目", self.create_demo_project),
            ("继续下一章", "写作", self.run_next_chapter),
            ("运行自检（3 章）", "设置", self.settings_page.run_selftest),
            ("切换深 / 浅色", "外观", self.toggle_theme),
        ])
        return commands

    def open_palette(self) -> None:
        palette = CommandPalette(self.build_commands(), self)
        palette.exec()
        chosen = palette.selected_command()
        if chosen is not None:
            QTimer.singleShot(0, chosen[2])

    # ------------------------------------------------------------------ 收尾
    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.workspace.shutdown()
        self.chapters_page.shutdown()
        self.wizard_page.shutdown()
        super().closeEvent(event)


def main(argv: Optional[List[str]] = None) -> int:
    app = QApplication.instance() or QApplication(list(argv) if argv is not None else sys.argv)
    app.setApplicationName("AINovel")
    app.setOrganizationName("AINovel")
    window = MainWindow(app)
    window.show()
    return int(app.exec())


if __name__ == "__main__":
    raise SystemExit(main())
