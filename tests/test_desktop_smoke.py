# tests/test_desktop_smoke.py
# -*- coding: utf-8 -*-
"""桌面端冒烟测试：offscreen 启动、三页渲染、打开章节、批量保护、流式停止保留。

全部走 mock 项目，不调用真实模型；没有安装 PySide6 时整组跳过。
"""

from __future__ import annotations

import os
import subprocess
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ainovel import api  # noqa: E402
from desktop.app import MainWindow, NAV_ITEMS  # noqa: E402
from desktop.command_palette import CommandPalette  # noqa: E402
from desktop.services import engine_bridge  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def window(qapp, project_dir):
    win = MainWindow(qapp)
    assert win.open_project(project_dir) is True
    yield win
    win.workspace.shutdown()
    win.chapters_page.shutdown()
    win.close()


def test_main_window_starts_with_nine_nav_items(window):
    assert window.nav_list.count() == 9
    assert window.stack.count() == 9
    labels = [window.nav_list.item(index).text() for index in range(window.nav_list.count())]
    assert labels == [label for _key, label in NAV_ITEMS]
    assert labels == ["首页", "向导", "设定库", "章表", "写作台", "前情回顾", "体检中心", "版本历史", "设置"]


def test_three_implemented_pages_render(window):
    for key in ("home", "chapters", "workspace"):
        window.show_page(key)
        assert window.stack.currentWidget() is window.pages[key]
    window.show_page("chapters")
    assert window.chapters_page.model.rowCount() == 3
    assert window.chapters_page.model.columnCount() == 5
    window.show_page("workspace")
    assert window.workspace.chapter_combo.count() == 3
    window.show_page("home")
    assert window.pages["home"].path_label.text() == window.project_dir


def test_open_chapter_loads_body(window, project_dir):
    api.run(project_dir, chapters="1-2", provider="mock")
    window.workspace.refresh()
    assert window.workspace.open_chapter(1) is True
    assert window.workspace.editor.toPlainText().strip()
    assert window.workspace.chapter_combo.currentData() == 1
    assert "第 1 章" in window.workspace.status_label.text()
    assert window.workspace.open_chapter(2) is True
    assert "第 2 章" in window.workspace.status_label.text()


def test_issue_marks_are_paragraph_scoped(window):
    window.workspace.editor.setPlainText("第一段。\n\n第二段。\n\n第三段。")
    issues = [
        {"paragraph": 1, "severity": "major", "code": "style.long_sentence",
         "message": "句子过长", "suggestion": "拆句"},
        {"paragraph": None, "severity": "minor", "code": "rule.foreshadow_overdue",
         "message": "伏笔逾期", "suggestion": ""},
    ]
    window.workspace._populate_issues(issues)
    window.workspace._highlight_issues(window.workspace.editor.toPlainText(), issues)
    assert window.workspace.issue_list.count() == 2
    assert len(window.workspace.editor.extraSelections()) == 1
    located = [
        window.workspace.issue_list.item(index).data(Qt.UserRole)
        for index in range(window.workspace.issue_list.count())
    ]
    assert 1 in located and None in located


def test_batch_rerun_is_limited_to_three(window):
    ok, _message = window.chapters_page.batch_allowed([1, 2, 3])
    assert ok is True
    ok, message = window.chapters_page.batch_allowed([1, 2, 3, 4])
    assert ok is False
    assert "3" in message
    assert window.chapters_page.request_rerun([1, 2, 3, 4], confirm=False) is False
    assert window.chapters_page._worker is None
    assert window.chapters_page.last_error


def test_stop_keeps_partial_content(window, project_dir):
    window.workspace._current_chapter = 1
    window.workspace._on_stream_finished("已经写下的第一段。", True)
    path = os.path.join(project_dir, "drafts", "0001.partial.md")
    assert os.path.exists(path)
    with open(path, encoding="utf-8") as f:
        assert "已经写下的第一段" in f.read()
    assert "已停止" in window.workspace.status_label.text()


def test_mock_stream_worker_builds_text_and_respects_stop():
    plan = {"chapter": 2, "title": "断刃", "goal": "查匕首", "characters_involved": ["沈砚"]}
    paragraphs = engine_bridge.MockStreamWorker.build_paragraphs(plan)
    assert len(paragraphs) >= 6
    assert "第2章" in paragraphs[0]

    worker = engine_bridge.MockStreamWorker(plan, delay_ms=0)
    chunks = []
    results = []
    worker.chunk.connect(chunks.append)
    worker.finished_text.connect(lambda text, stopped: results.append((text, stopped)))
    worker.run()
    assert chunks and results
    assert results[0][1] is False
    assert "断刃" in results[0][0]

    stopped = engine_bridge.MockStreamWorker(plan, delay_ms=0)
    stopped.request_stop()
    stopped_results = []
    stopped.finished_text.connect(
        lambda text, was_stopped: stopped_results.append((text, was_stopped))
    )
    stopped.run()
    assert stopped_results == [("", True)]


def test_theme_toggle(window):
    before = window.theme_mode
    after = window.toggle_theme()
    assert after != before
    assert after in ("dark", "light")
    assert window.toggle_theme() == before


def test_command_palette_interface(window):
    commands = window.build_commands()
    names = [name for name, _category, _callback in commands]
    assert "继续下一章" in names
    assert any("前往：写作台" in name for name in names)
    palette = CommandPalette(commands)
    palette.input.setText("写作台")
    assert palette.list.count() >= 1
    palette.close()


def test_hundred_chapter_table(qapp, tmp_path):
    project = tmp_path / "long-novel"
    api.create_project(str(project), chapters=120, words_per_chapter=300, provider="mock")
    win = MainWindow(qapp)
    try:
        assert win.open_project(str(project)) is True
        assert win.chapters_page.model.rowCount() == 120
        assert win.chapters_page.model.item(119, 0).text() == "120"
    finally:
        win.close()


def test_missing_pyside_hint(monkeypatch, capsys):
    import desktop.__main__ as entry

    def boom():
        raise ModuleNotFoundError("No module named 'PySide6'", name="PySide6")

    monkeypatch.setattr(entry, "_load_app", boom)
    assert entry.main() == 2
    assert "pip install PySide6" in capsys.readouterr().err


def test_python_m_desktop_starts(tmp_path):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=ROOT)
    proc = subprocess.Popen(
        [sys.executable, "-m", "desktop"],
        cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            proc.wait(timeout=3)
    finally:
        proc.kill()
        proc.wait()
    stderr = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
    assert "Traceback" not in stderr
