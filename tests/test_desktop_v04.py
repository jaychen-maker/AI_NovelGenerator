# tests/test_desktop_v04.py
# -*- coding: utf-8 -*-
"""v0.4 桌面页测试：向导单步重跑、设置持久化、体检定位/忽略、前情层级切换。"""

from __future__ import annotations

import json
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from ainovel import api  # noqa: E402
from desktop.app import MainWindow  # noqa: E402
from desktop.services import user_config  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def wait_idle(page, qapp, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while page._worker is not None and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    qapp.processEvents()
    assert page._worker is None, "后台阶段没有在超时内结束"


@pytest.fixture
def user_window(qapp, project_dir, tmp_path, monkeypatch):
    monkeypatch.setenv("AINOVEL_CONFIG_DIR", str(tmp_path / "user-config"))
    win = MainWindow(qapp)
    assert win.open_project(project_dir) is True
    yield win
    win.close()


def test_wizard_edit_confirm_and_rerun_all_stages(user_window, qapp, project_dir):
    page = user_window.wizard_page
    user_window.show_page("wizard")
    assert page.stage_list.count() == 6

    assert page.select_stage("seed")
    seed = json.loads(page.editor.toPlainText())
    seed["logline"] = "新的种子：沈砚在账册里发现一封写给死人的信。"
    page.editor.setPlainText(json.dumps(seed, ensure_ascii=False, indent=2))
    assert page.save_editor() is True
    on_disk = json.loads(open(os.path.join(project_dir, "outline", "seed.json"),
                              encoding="utf-8").read())
    assert on_disk["logline"].startswith("新的种子")

    assert page.confirm_and_next() is True
    assert page.current_stage == "premise"
    state = json.loads(open(os.path.join(project_dir, "outline", "wizard_state.json"),
                            encoding="utf-8").read())
    assert "seed" in state["confirmed"]

    for stage in ("premise", "cast", "world", "volume_outline", "chapter_table"):
        assert page.select_stage(stage)
        assert page.start_stage(force=True) is True
        wait_idle(page, qapp)
        assert page.last_result.get("stage") == stage
        assert page.editor.toPlainText().strip()
    assert page.current_stage == "chapter_table"
    chapter_table = json.loads(page.editor.toPlainText())
    assert len(chapter_table.get("chapters") or []) == 3


def test_settings_save_and_reload(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("AINOVEL_CONFIG_DIR", str(tmp_path / "cfg"))
    win = MainWindow(qapp)
    page = win.settings_page
    assert page.select_role("writer")
    assert page.provider_combo.findData("mock") >= 0
    # v0.7.0：Mock 是离线演示，测试连接必须明确「无需连接」，不能再假成功
    assert page.test_connection() is False
    assert "无需连接" in page.status.text()
    assert page.provider_combo.findData("ollama") >= 0
    page.provider_combo.setCurrentIndex(page.provider_combo.findData("ollama"))
    page.base_url_edit.setText("http://127.0.0.1:11434")
    page.model_edit.setText("qwen3:14b")
    page.api_key_edit.setText("")
    page.auto_local.setChecked(False)
    assert page.save_settings() is True
    path = user_config.config_path()
    assert os.path.isfile(path)
    saved = json.loads(open(path, encoding="utf-8").read())
    assert saved["roles"]["writer"]["provider"] == "ollama"
    assert saved["roles"]["writer"]["model"] == "qwen3:14b"
    assert saved["policy"]["auto_switch_local"] is False
    win.close()

    reopened = MainWindow(qapp)
    assert reopened.user_config["roles"]["writer"]["provider"] == "ollama"
    assert reopened.user_config["roles"]["writer"]["model"] == "qwen3:14b"
    reopened.settings_page.select_role("writer")
    assert reopened.settings_page.provider_combo.currentData() == "ollama"
    assert reopened.settings_page.model_edit.text() == "qwen3:14b"
    assert reopened.settings_page.auto_local.isChecked() is False
    reopened.close()


def test_health_locates_paragraph_and_can_ignore(user_window, project_dir):
    api.run(project_dir, chapters="1-2", provider="mock")
    final_path = os.path.join(project_dir, "chapters", "0001.md")
    with open(final_path, "a", encoding="utf-8") as handle:
        handle.write("\n\n这一段的情绪难以形容，他不由得停住。\n")
    page = user_window.health_page
    user_window.show_page("health")
    page.run_check()
    assert page.items, "体检应能命中新增的文风问题"
    target = next(index for index, item in enumerate(page.items)
                  if str(item.get("code") or "").startswith("style."))
    issue = page.items[target]
    assert page.locate_issue(target) is True
    assert user_window.stack.currentWidget() is user_window.pages["workspace"]
    assert user_window.workspace._current_chapter == issue["chapter"]
    assert user_window.workspace.focused_paragraph == issue.get("paragraph")

    user_window.show_page("health")
    page.run_check()
    row = next(index for index, item in enumerate(page.items) if item.get("key") == issue.get("key"))
    page.table.selectRow(row)
    before = len(page.items)
    assert page.ignore_selected() is True
    assert len(page.items) == before - 1
    assert issue["key"] not in [item.get("key") for item in page.items]
    saved = user_config.load()
    assert issue["key"] in saved["ignored_issues"]


def test_recap_level_switch(qapp, tmp_path, monkeypatch):
    project = tmp_path / "ten-chapters"
    api.create_project(str(project), chapters=12, words_per_chapter=600, provider="mock")
    api.run(str(project), chapters="1-12", provider="mock")
    monkeypatch.setenv("AINOVEL_CONFIG_DIR", str(tmp_path / "cfg"))
    win = MainWindow(qapp)
    try:
        assert win.open_project(str(project)) is True
        page = win.recap_page
        win.show_page("recap")
        assert page.counts["L0"] == 12
        assert page.counts["L1"] == 2
        assert page.counts["L2"] == 1
        assert page.counts["L3"] == 1

        assert page.select_level("L2") is True
        assert page.counts["L2"] == 1
        assert page.block_list.count() == 1
        assert "第 1–10 章" in page.detail.toPlainText() or "第1–10章" in page.detail.toPlainText()

        assert page.select_level("L3") is True
        assert page.block_list.count() == 1
        assert "第一卷" in page.detail.toPlainText()

        assert page.select_level("L0") is True
        assert page.block_list.count() == 12
        page.block_list.setCurrentRow(4)
        qapp.processEvents()
        assert "第 005 章" in page.detail.toPlainText() or "第005章" in page.detail.toPlainText()
    finally:
        win.close()
