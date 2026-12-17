# tests/test_v079_regressions.py
# -*- coding: utf-8 -*-
"""v0.7.9 回归：签名混排崩溃、空 events、body_state 语义、自检部分成功。"""

from __future__ import annotations

import json
import os

from conftest import make_runner
from ainovel import __version__, selftest
from ainovel.engine.chapter import _issue_signature
from ainovel.engine.extract import normalize_delta
from ainovel.llm.mock import MockProvider
from ainovel.store import bible
from ainovel.util import read_json

PROJECTION = {"characters": {
    "C-001": {"id": "C-001", "name": "周牧", "aliases": ["老周"]},
    "C-002": {"id": "C-002", "name": "陈鹤", "aliases": []},
}}


# --------------------------------------------------------------------------- P0-1


def test_issue_signature_sorts_mixed_paragraphs():
    rows = [
        ("reviewer.人物动机突变", 2, "major"),
        ("reviewer.逻辑断裂", None, "minor"),
        ("reviewer.人物动机突变", None, "minor"),
    ]
    signatures = sorted(_issue_signature(
        {"code": code, "paragraph": paragraph, "severity": severity, "message": ""})
        for code, paragraph, severity in rows)
    assert len(signatures) == 3
    for code, paragraph, severity, message in signatures:
        assert isinstance(code, str) and isinstance(paragraph, int)
        assert isinstance(severity, str) and isinstance(message, str)
    assert signatures == sorted(signatures)


def test_chapter_with_unlocated_reviewer_issue_commits(store):
    provider = MockProvider("mock", reviewer_issues=[
        {"type": "人物动机突变", "severity": "major", "paragraph": 2,
         "message": "人物动机突变"},
        {"type": "逻辑断裂", "severity": "minor", "paragraph": None,
         "message": "逻辑断裂"},
        {"type": "人物动机突变", "severity": "minor", "paragraph": None,
         "message": "人物动机突变"},
    ])
    runner, _p, _r = make_runner(store, provider=provider, min_words_ratio=0)
    result = runner.run(1)
    assert result.committed is True

    # 断点恢复再走一次缓存签名比较，也不许因 None 段号抛 TypeError
    resumed = runner.run(1, resume=True)
    assert resumed.committed is True


# --------------------------------------------------------------------------- P0-2


def test_empty_events_generate_fallback_event():
    notes: list = []
    delta = normalize_delta({"events": [], "l0": {"summary": "周牧核对账册"}}, 1,
                            projection=PROJECTION,
                            plan_row={"characters_involved": ["C-001"], "goal": "核对账册"},
                            text="周牧把账册翻到最后一页。", notes=notes)

    assert len(delta["events"]) == 1
    assert delta["events"][0]["participants"] == ["C-001"]
    assert "周牧核对账册" in delta["events"][0]["summary"]
    assert "events_fallback" in notes
    assert "participants_fallback" in notes


def test_empty_events_merge_supporting_name_from_text():
    notes: list = []
    delta = normalize_delta({"events": []}, 1, projection=PROJECTION,
                            plan_row={"characters_involved": ["C-001"], "goal": "核对账册"},
                            text="陈鹤在走廊尽头等他，手里拿着旧信封。", notes=notes)

    participants = delta["events"][0]["participants"]
    assert participants == ["C-001", "C-002"]
    assert "participants_name_match" in notes


def test_commit_writes_non_empty_events(store):
    empty = json.dumps({
        "chapter": 1, "events": [], "state_changes": [], "relation_changes": [],
        "new_entities": [], "threads": {"opened": [], "advanced": [], "closed": []},
        "world_claims": [], "l0": {"summary": "第1章：核对账册", "events": []},
    }, ensure_ascii=False)
    provider = MockProvider("mock", overrides={"extract": empty})
    runner, _p, _r = make_runner(store, provider=provider, min_words_ratio=0)
    result = runner.run(1)

    assert result.committed is True
    saved = read_json(bible.delta_path(store.root, 1), {})
    assert saved.get("events")
    assert saved["events"][0].get("participants")


# --------------------------------------------------------------------------- P1-3


def test_body_state_action_text_becomes_unknown_with_notes():
    notes: list = []
    delta = normalize_delta({
        "state_changes": [{"char": "C-001", "field": "body_state",
                           "to": "指尖因紧张而微微颤抖", "cause": "紧张", "evidence": "正文"}],
    }, 1, projection=PROJECTION, notes=notes)

    changes = {(item["char"], item["field"]): item["to"] for item in delta["state_changes"]}
    assert changes[("C-001", "body_state")] == "未知"
    assert "紧张" in changes[("C-001", "emotional_state")]
    assert changes[("C-001", "physical_notes")] == "指尖因紧张而微微颤抖"
    assert any(note.startswith("body_state_invalid") for note in notes)


def test_body_state_whitelist_still_passes():
    notes: list = []
    delta = normalize_delta({
        "state_changes": [{"char": "C-001", "field": "body_state",
                           "to": "右臂受伤", "cause": "冲突", "evidence": "正文"}],
    }, 1, projection=PROJECTION, notes=notes)

    changes = {(item["char"], item["field"]): item["to"] for item in delta["state_changes"]}
    assert changes[("C-001", "body_state")] == "右臂受伤"
    assert ("C-001", "physical_notes") not in changes
    assert not any(note.startswith("body_state_invalid") for note in notes)


# --------------------------------------------------------------------------- P1-4


def _flaky_runner(monkeypatch):
    from ainovel.engine.chapter import ChapterRunner

    original = ChapterRunner.run

    def run(self, chapter, **kwargs):
        if chapter == 2:
            raise RuntimeError("模拟第 2 章定稿崩溃")
        return original(self, chapter, **kwargs)

    monkeypatch.setattr(ChapterRunner, "run", run)


def test_selftest_keeps_partial_committed_chapter(tmp_path, monkeypatch):
    _flaky_runner(monkeypatch)
    out = tmp_path / "out"
    result = selftest.run_selftest(
        str(tmp_path / "project"), provider="mock", chapters=3, words_per_chapter=600,
        out_dir=str(out), timeout=10,
    )

    assert result["ok"] is False
    assert result.get("partial") is True
    assert (out / "chapters" / "0001.md").is_file()
    assert "部分完成" in (out / "report.html").read_text(encoding="utf-8")
    metrics = json.loads((out / "metrics.json").read_text(encoding="utf-8"))
    assert metrics.get("partial") is True
    assert metrics["totals"]["committed"] >= 1

    rc = selftest.main([
        "--project", str(tmp_path / "project-cli"), "--provider", "mock",
        "--chapters", "3", "--words", "600", "--timeout", "10",
        "--out", str(tmp_path / "out-cli"),
    ])
    assert rc != 0


# --------------------------------------------------------------------------- 版本


def test_version_is_0_7_9():
    from desktop import __version__ as desktop_version

    assert __version__ == "0.7.9"
    assert desktop_version == "0.7.9"
    assert os.path.basename(__file__).startswith("test_v079")
