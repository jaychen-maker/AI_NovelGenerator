# tests/test_summaries_l2_l3.py
# -*- coding: utf-8 -*-
"""验收点：L2（每 10 章）/ L3（每卷）生成、字段完整、失效与刷新。"""

from __future__ import annotations

import json
import os

from ainovel import api
from ainovel.store import summaries
from ainovel.store.project import ProjectStore


def _read(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _ten_chapter_project(tmp_path, chapters=10):
    project = tmp_path / "ten"
    api.create_project(str(project), chapters=chapters, words_per_chapter=300, provider="mock")
    # 让卷在 10 章结束，验证 L3 在卷末触发
    volumes_path = os.path.join(str(project), "outline", "volumes.json")
    volumes = _read(volumes_path)
    volumes["volumes"][0]["chapter_range"] = [1, chapters]
    with open(volumes_path, "w", encoding="utf-8") as f:
        json.dump(volumes, f, ensure_ascii=False)
    return str(project)


def test_l2_generated_every_ten_chapters(tmp_path):
    project = _ten_chapter_project(tmp_path)
    report = api.run(project, chapters="1-10", provider="mock")
    assert not report.stopped_reason

    l2_path = os.path.join(project, "summaries", "blocks10", "0001-0010.json")
    assert os.path.exists(l2_path), "第 10 章应触发 L2"
    l2 = _read(l2_path)
    assert l2["level"] == "L2"
    assert l2["range"] == [1, 10]
    assert l2["stale"] is False
    assert l2["revision"] >= 1
    assert l2["summary"]
    assert l2["events"]
    assert len(l2["blocks_l1"]) == 2
    assert [block["range"] for block in l2["blocks_l1"]] == [[1, 5], [6, 10]]
    assert "state_delta" in l2 and "open_threads" in l2


def test_l3_generated_at_volume_end(tmp_path):
    project = _ten_chapter_project(tmp_path)
    api.run(project, chapters="1-10", provider="mock")

    l3_path = os.path.join(project, "summaries", "volumes", "V1.json")
    assert os.path.exists(l3_path), "卷末应触发 L3"
    l3 = _read(l3_path)
    assert l3["level"] == "L3"
    assert l3["volume"]["id"] == "V1"
    assert l3["range"] == [1, 10]
    assert l3["stale"] is False
    assert l3["summary"]
    assert l3["blocks_l2"], "L3 应引用 L2 块"
    assert l3["range"] == [1, 10]


def test_refresh_marks_stale_and_recomputes(tmp_path):
    project = _ten_chapter_project(tmp_path)
    api.run(project, chapters="1-10", provider="mock")
    store = ProjectStore(project)

    l1_path = store.paths.l1_json(1, 5)
    l2_path = store.paths.l2_json(1, 10)
    l1_before = _read(l1_path)
    l2_before = _read(l2_path)

    # 重写第 3 章摘要，模拟章节内容被修改后重新提交
    summaries.write_l0(store, 3, {
        "summary": "改写后的第三章：沈砚在柴房找到第二只木箱。",
        "events": [{"summary": "发现第二只木箱", "chapter": 3}],
        "state_delta": [],
        "open_threads": ["木箱"],
    }, overwrite=True)

    result = summaries.refresh_hierarchy(store, 3)
    assert result["stale_marked"], "覆盖章的上级摘要应先被标记 stale"
    assert result["recomputed"]

    l1_after = _read(l1_path)
    l2_after = _read(l2_path)
    assert l1_after["revision"] == l1_before["revision"] + 1
    assert l1_after["stale"] is False
    assert "第二只木箱" in l1_after["summary"]
    assert l2_after["revision"] == l2_before["revision"] + 1
    assert l2_after["stale"] is False


def test_mark_stale_keeps_old_content(tmp_path):
    project = _ten_chapter_project(tmp_path)
    api.run(project, chapters="1-10", provider="mock")
    store = ProjectStore(project)

    l2_path = store.paths.l2_json(1, 10)
    before = _read(l2_path)
    marked = summaries.mark_stale(store, 4)
    assert marked
    after = _read(l2_path)
    assert after["stale"] is True
    assert after["summary"] == before["summary"], "标记失效不能清空旧摘要"
    assert after["stale_reason"] == "chapter_4_rewritten"


def test_l2_not_generated_before_ten_chapters(store):
    from conftest import make_runner

    runner, _provider, _router = make_runner(store)
    for chapter in (1, 2, 3):
        runner.run(chapter)
    assert not os.path.exists(store.paths.l2_json(1, 10))
    assert summaries.read_l2(store, 3) is None
