# tests/test_desktop_v06.py
# -*- coding: utf-8 -*-
"""v0.6 桌面端：版本历史页、写作台编辑与 span 修订、评审合并/降级、真实流式停止保留。"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from ainovel import api  # noqa: E402
from ainovel.domain import LLMResponse  # noqa: E402
from ainovel.store import versions  # noqa: E402
from ainovel.util import read_text  # noqa: E402
from desktop.app import MainWindow  # noqa: E402
from desktop.services import engine_bridge, user_config  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def window(qapp, project_dir, tmp_path, monkeypatch):
    monkeypatch.setenv("AINOVEL_CONFIG_DIR", str(tmp_path / "cfg"))
    win = MainWindow(qapp)
    assert win.open_project(project_dir) is True
    yield win
    win.workspace.shutdown()
    win.close()


# --------------------------------------------------------------------------- 版本历史页


def test_history_page_lists_versions_diffs_and_restores_branch(window, project_dir):
    api.run(project_dir, chapters=[1], provider="mock")
    page = window.history_page
    window.show_page("history")
    page.refresh()

    assert page.chapter_combo.count() == 3
    assert page.version_list.count() >= 2, "至少有草稿与终稿两个版本"
    labels = [page.version_list.item(index).text()
              for index in range(page.version_list.count())]
    assert any("[终稿]" in text for text in labels)

    comparison = page.compare_previous()
    assert comparison["ops"]
    assert "stats" in comparison and "added" in comparison["stats"]
    assert page.diff_view.toPlainText().strip()

    final_path = os.path.join(project_dir, "chapters", "0001.md")
    before_text = read_text(final_path)
    before_count = page.version_list.count()
    assert page.restore_selected() is True
    assert page.version_list.count() == before_count + 1
    assert read_text(final_path) == before_text, "恢复分支不能改动终稿"
    assert "新建分支" in page.status_label.text()

    kinds = [row["kind"] for row in engine_bridge.version_list(project_dir, 1)]
    assert "branch" in kinds
    branch = next(row for row in engine_bridge.version_list(project_dir, 1)
                  if row["kind"] == "branch")
    assert branch["parent"]
    assert branch["branch"].startswith("restore-")


def test_history_page_handles_chapter_without_versions(window):
    page = window.history_page
    window.show_page("history")
    page.refresh()
    page.chapter_combo.setCurrentIndex(2)  # 第 3 章未生成
    assert page.version_list.count() == 0
    assert "还没有版本记录" in page.status_label.text()


# --------------------------------------------------------------------------- 写作台编辑


def test_workspace_paragraph_edit_saves_draft(window, project_dir):
    api.run(project_dir, chapters=[1], provider="mock")
    window.workspace.refresh()
    assert window.workspace.open_chapter(1) is True
    window.workspace.editor.setPlainText(
        window.workspace.editor.toPlainText().strip() + "\n\n写作台新加的一段。"
    )
    assert window.workspace.save_draft() is True

    draft_path = os.path.join(project_dir, "drafts", "0001.draft.md")
    assert "写作台新加的一段" in read_text(draft_path)
    kinds = [row["kind"] for row in engine_bridge.version_list(project_dir, 1)]
    assert "draft" in kinds
    assert "已保存草稿" in window.workspace.status_label.text()


def test_workspace_applies_span_revision(window, project_dir, monkeypatch):
    api.run(project_dir, chapters=[1], provider="mock")
    window.workspace.refresh()
    assert window.workspace.open_chapter(1) is True
    original = window.workspace.editor.toPlainText()
    issue = {
        "paragraph": 0, "severity": "major", "code": "style.banned_word",
        "message": "出现禁用词", "span": [0, 1], "suggestion": "改",
    }
    window.workspace._populate_issues([issue])
    window.workspace.issue_list.setCurrentRow(0)

    class FakeInput:
        @staticmethod
        def getMultiLineText(*_args, **_kwargs):
            return ("改", True)

    monkeypatch.setattr("desktop.pages.workspace.QInputDialog", FakeInput)
    assert window.workspace.apply_selected_revision() is True
    new_text = window.workspace.editor.toPlainText()
    assert new_text.startswith("改")
    assert new_text[1:] == original[1:]
    kinds = [row["kind"] for row in engine_bridge.version_list(project_dir, 1)]
    assert "revision" in kinds


# --------------------------------------------------------------------------- 体检中心评审


def _inject_style_issue(project_dir) -> None:
    final_path = os.path.join(project_dir, "chapters", "0001.md")
    with open(final_path, "a", encoding="utf-8") as handle:
        handle.write("\n\n这一段的情绪难以形容，他不由得停住。\n")


def test_health_merges_reviewer_issues(window, project_dir, monkeypatch):
    api.run(project_dir, chapters=[1], provider="mock")
    _inject_style_issue(project_dir)

    def fake_review(project_dir, chapter, *, roles=None, text=None):
        return {
            "chapter": chapter,
            "issues": [{
                "code": "reviewer.logic", "kind": "reviewer", "severity": "blocker",
                "message": "人物动机突变（LLM 评审）", "paragraph": 0, "span": None,
            }],
            "degraded": [],
            "available": True,
        }

    monkeypatch.setattr("desktop.services.engine_bridge.api.review_chapter", fake_review)
    report = window.health_page.run_check()
    window.show_page("health")

    assert report["review"]["enabled"] is True
    assert report["review"]["issues"] >= 1
    assert any(item.get("kind") == "reviewer" for item in window.health_page.items)
    assert any(item.get("kind") == "style" for item in window.health_page.items)
    assert "评审" in window.health_page.summary.text()


def test_health_degrades_to_rules_only_with_reason(window, project_dir, monkeypatch):
    api.run(project_dir, chapters=[1], provider="mock")
    _inject_style_issue(project_dir)

    def broken_review(project_dir, chapter, *, roles=None, text=None):
        return {"chapter": chapter, "issues": [], "degraded": ["review_degraded:network"],
                "available": False}

    monkeypatch.setattr("desktop.services.engine_bridge.api.review_chapter", broken_review)
    report = window.health_page.run_check()
    window.show_page("health")

    assert report["review"]["degraded"]
    assert report["items"], "评审不可用时仍要显示规则/文风结果"
    assert "不可用" in window.health_page.summary.text()
    assert "review_degraded" in window.health_page.summary.text()


# --------------------------------------------------------------------------- 真实流式


class FakeStreamProvider:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    def stream_complete(self, binding, request, on_chunk=None, should_stop=None):
        pieces = []
        for piece in self.chunks:
            if should_stop and should_stop():
                return LLMResponse(text="".join(pieces), finish_reason="stopped")
            pieces.append(piece)
            if on_chunk:
                on_chunk(piece)
        return LLMResponse(text="".join(pieces), finish_reason="stop")


def test_real_stream_worker_stops_and_keeps_partial(project_dir):
    roles = {
        "schema_version": 1,
        "roles": {"writer": {"bindings": [{
            "name": "fake-writer", "provider": "fake", "model": "fake-model",
            "temperature": 0.8, "max_output": 2000, "local": True,
        }]}},
    }
    fake = FakeStreamProvider(["第一段。", "第二段。", "第三段。", "第四段。"])
    worker = engine_bridge.RealStreamWorker(
        project_dir, 1, roles=roles, providers={"fake": fake},
    )
    chunks = []
    results = []

    def on_chunk(piece):
        chunks.append(piece)
        if len(chunks) >= 2:
            worker.request_stop()

    worker.chunk.connect(on_chunk)
    worker.finished_text.connect(lambda text, stopped: results.append((text, stopped)))
    worker.run()

    assert results, "worker 必须发出结束信号"
    text, stopped = results[0]
    assert stopped is True
    assert text == "".join(chunks) == "第一段。第二段。"
    assert not os.path.exists(os.path.join(project_dir, "chapters", "0001.md"))

    saved = engine_bridge.save_partial(project_dir, 1, text)
    assert saved == "drafts/0001.partial.md"
    partial = read_text(os.path.join(project_dir, "drafts", "0001.partial.md"))
    assert "第一段" in partial


def test_workspace_uses_mock_stream_by_default(window):
    role = user_config.find_role(window.user_config, "writer")
    assert role["provider"] == "mock"
    window.workspace.refresh()
    assert "mock" in window.workspace.generate_btn.text()


def test_versions_dir_lives_inside_project(project_dir):
    api.run(project_dir, chapters=[1], provider="mock")
    assert os.path.isdir(os.path.join(project_dir, "versions", "0001"))
    rows = versions.list_versions(project_dir, 1)
    assert all(row["chapter"] == 1 for row in rows)
