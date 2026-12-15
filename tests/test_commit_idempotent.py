# tests/test_commit_idempotent.py
# -*- coding: utf-8 -*-
"""验收点：重复 commit 不覆盖账本；冲突增量写 conflicts/ 并保留旧账本。"""

from __future__ import annotations

import json
import os

from conftest import make_runner
from ainovel.store import bible
from ainovel.util import read_json, read_text


def test_duplicate_commit_keeps_ledger_untouched(store):
    runner, _provider, _router = make_runner(store)
    first = runner.run(1)
    assert first.committed is True

    delta_path = bible.delta_path(store.root, 1)
    assert os.path.exists(delta_path)
    delta_before = read_text(delta_path)
    chars_path = os.path.join(store.root, "story_bible", "characters.json")
    chars_before = read_text(chars_path)

    second = runner.run(1, resume=False)  # 强制重跑整章
    assert second.committed is True
    assert second.duplicate_commit is True

    assert read_text(delta_path) == delta_before, "重复提交不能改写已有增量"
    assert read_text(chars_path) == chars_before, "重复提交不能污染设定库"

    delta = read_json(delta_path, {})
    assert [issue for issue in bible.validate_delta(delta) if issue.get("level") == "ERROR"] == []
    assert delta["chapter"] == 1


def test_conflicting_delta_writes_conflict_file_not_overwrite(store):
    old_delta = {"chapter": 1, "events": [{"summary": "旧版本事件"}], "state_changes": []}
    bible.append_delta(store.root, old_delta)
    delta_path = bible.delta_path(store.root, 1)
    before = read_text(delta_path)

    runner, _provider, _router = make_runner(store)
    result = runner.run(1)

    assert result.committed is True
    assert read_text(delta_path) == before, "冲突时保留旧账本"
    conflict_path = store.paths.conflict_json(1)
    assert os.path.exists(conflict_path)
    conflict = read_json(conflict_path, {})
    assert conflict["chapter"] == 1
    assert "existing" in conflict and "incoming" in conflict
    assert any("ledger_conflict" in note for note in result.degraded)


def test_delta_projection_visible_after_commit(store):
    runner, _provider, _router = make_runner(store)
    runner.run(1)
    projection = bible.project_state(store.root, 1)
    assert projection["events"], "增量账本应能被投影出事件"
    assert projection["last_chapter"] == 1
    assert len(projection["characters"]) >= 2, "非 demo 项目只应出现真实设定人物"


def test_commit_writes_summary_and_index(store):
    runner, _provider, _router = make_runner(store)
    runner.run(1)
    assert os.path.exists(store.paths.l0_json(1))
    l0 = read_json(store.paths.l0_json(1), {})
    assert l0.get("level") == "L0" and l0.get("summary")

    meta = read_json(os.path.join(store.paths.index_dir, "meta.json"), {})
    assert meta.get("chapters_indexed") == 1
    chunks = read_text(os.path.join(store.paths.index_dir, "chunks.jsonl")).strip().splitlines()
    assert chunks and json.loads(chunks[0])["chapter"] == 1
