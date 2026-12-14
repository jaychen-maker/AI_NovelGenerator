# tests/test_index_rebuild.py
# -*- coding: utf-8 -*-
"""验收点：换嵌入模型后 index/meta.json 签名失效并显式重建。"""

from __future__ import annotations

import os

import pytest

from ainovel import api
from ainovel.retrieval import ensure_index, index_status, rebuild, search
from ainovel.store.project import ProjectStore


def _switch_embedding(store: ProjectStore, model: str, dim: int) -> None:
    project = store.load()
    project["settings"]["retrieval"]["embedding"] = {
        "provider": "hash", "model": model, "dim": dim, "normalize": True,
    }
    store.save(project)


def test_signature_change_triggers_rebuild(project_dir, store):
    api.run(project_dir, chapters="1-2", provider="mock")
    before = index_status(store)
    assert before["backend"] == "local"
    assert before["collections"]["chapters"] >= 1

    _switch_embedding(store, "ainovel-hash-256", 256)

    # 检索发现签名不一致：先回退关键词，不拿旧向量硬算
    stale = search(store, "檀香 沈砚", chapter=3)
    assert stale.backend == "keyword"
    assert any("index_stale" in note for note in stale.degraded)

    state = ensure_index(store)
    assert state["ok"] is True
    assert state["rebuilt"] is True
    assert state["rebuilt_reason"] == "signature_changed"
    assert state["previous_signature"] == before["signature"]

    after = index_status(store)
    assert after["signature"] != before["signature"]
    assert after["embedding"]["model"] == "ainovel-hash-256"
    assert after["embedding"]["dim"] == 256

    fresh = search(store, "檀香 沈砚", chapter=3)
    assert fresh.backend == "local"


def test_rebuild_reads_committed_chapters(project_dir, store):
    api.run(project_dir, chapters="1-3", provider="mock")
    state = rebuild(store, reason="test_rebuild")
    assert state["rebuilt_chapters"] == 3
    assert state["collections"]["chapters"] >= 3

    chunks_path = os.path.join(project_dir, "index", "vectors", "chapters.jsonl")
    assert os.path.exists(chunks_path)


def test_chroma_backend_when_available(project_dir, store):
    pytest.importorskip("chromadb")
    api.run(project_dir, chapters="1", provider="mock")
    project = store.load()
    project["settings"]["retrieval"]["backend"] = "chroma"
    store.save(project)

    state = ensure_index(store, force=True)
    assert state["ok"] is True
    assert state["backend"] == "chroma"
    assert index_status(store)["backend"] == "chroma"

    result = search(store, "檀香 沈砚", chapter=2)
    assert result.backend == "chroma"
    assert result.hits
