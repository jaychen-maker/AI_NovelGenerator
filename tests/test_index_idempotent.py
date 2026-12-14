# tests/test_index_idempotent.py
# -*- coding: utf-8 -*-
"""验收点：三集合向量索引的幂等写入、元数据、章节过滤与关键词降级。"""

from __future__ import annotations

import json
import os

from ainovel import api
from ainovel.retrieval import index_chapter, index_status, rebuild, search
from ainovel.store.project import ProjectStore

TEXT = ("青石巷的檐水还在滴。沈砚把铜钥匙收进袖口，指腹在封口上蹭了一下。廊下没人。\n\n"
        "门从里面推开。阿棠站在半步外，肩膀抵着门框。“你来晚了。”沈砚没接话，把伞靠在墙边。")


def _vector_rows(project_dir, collection="chapters"):
    path = os.path.join(project_dir, "index", "vectors", f"{collection}.jsonl")
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def test_same_chapter_reindex_is_idempotent(project_dir, store):
    meta = {"cast": ["沈砚", "阿棠"], "scene": "青石巷顾宅", "title": "檀香"}
    long_text = "\n\n".join(TEXT for _ in range(6))
    index_chapter(store, 1, long_text, meta)
    first = _vector_rows(project_dir)
    assert len(first) >= 2
    assert all(row["metadata"]["chapter"] == 1 for row in first)
    assert all(row["metadata"]["type"] == "chapter" for row in first)
    assert all(row["metadata"]["cast"] == "沈砚,阿棠" for row in first)
    assert all(row["metadata"]["scene"] == "青石巷顾宅" for row in first)

    index_chapter(store, 1, long_text, meta)
    second = _vector_rows(project_dir)
    assert [row["id"] for row in second] == [row["id"] for row in first], "重复索引不能新增块"
    assert len({row["id"] for row in second}) == len(second)

    # 内容变短：先删后插，旧块不能残留
    index_chapter(store, 1, TEXT, meta)
    shorter = _vector_rows(project_dir)
    assert len(shorter) < len(second)
    assert all(row["metadata"]["chapter"] == 1 for row in shorter)


def test_search_returns_metadata_and_filters_future_chapters(project_dir, store):
    meta = {"cast": ["沈砚"], "scene": "青石巷顾宅", "title": "檀香"}
    index_chapter(store, 1, TEXT, meta)

    future = search(store, "青石巷 檀香 沈砚", chapter=1)
    chapter_hits = [hit for hit in future.hits if hit["collection"] == "chapters"]
    assert chapter_hits == [], "第 1 章不能召回自身"

    later = search(store, "青石巷 铜钥匙 沈砚", chapter=2)
    assert later.backend == "local"
    assert later.hits
    chapter_hits = [hit for hit in later.hits if hit["collection"] == "chapters"]
    assert chapter_hits and chapter_hits[0]["chapter"] == 1
    assert chapter_hits[0]["source"].startswith("0001#")
    assert chapter_hits[0]["type"] == "chapter"


def test_settings_and_knowledge_collections(project_dir, store):
    knowledge_dir = os.path.join(project_dir, "knowledge")
    os.makedirs(knowledge_dir, exist_ok=True)
    with open(os.path.join(knowledge_dir, "檀香考.md"), "w", encoding="utf-8") as f:
        f.write("檀香只随南洋商船入城，本城半年只到过一批。\n")

    state = rebuild(store, reason="test")
    assert state["ok"] is True
    assert state["collections"]["settings"] > 0
    assert state["collections"]["knowledge"] > 0

    result = search(store, "南洋商船 檀香", chapter=99)
    kinds = {hit["type"] for hit in result.hits}
    assert "knowledge" in kinds
    knowledge_hit = next(hit for hit in result.hits if hit["type"] == "knowledge")
    assert knowledge_hit["source"] == "knowledge/檀香考.md"


def test_keyword_backend_is_kept_as_fallback(project_dir, store):
    api.run(project_dir, chapters="1", provider="mock")
    project = store.load()
    project["settings"]["retrieval"]["backend"] = "keyword"
    store.save(project)

    result = search(store, "檀香 沈砚", chapter=2)
    assert result.backend == "keyword"
    assert result.hits
    assert result.degraded, "降级必须留下原因"

    status = index_status(store)
    assert status["backend"] in ("keyword", "local")


def test_index_status_reports_collections(project_dir, store):
    api.run(project_dir, chapters="1", provider="mock")
    status = index_status(store)
    assert status["backend"] == "local"
    assert status["signature"]
    assert status["collections"]["chapters"] >= 1
    assert status["embedding"]["provider"] == "hash"
