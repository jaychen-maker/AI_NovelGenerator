# tests/test_desktop_v05.py
# -*- coding: utf-8 -*-
"""v0.5：设定库编辑/校验、嵌入与重排角色链接、macOS 启动脚本语法。"""

from __future__ import annotations

import json
import os
import subprocess

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from ainovel import api  # noqa: E402
from desktop.app import MainWindow  # noqa: E402
from desktop.services import bible_bridge, user_config  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def user_window(qapp, project_dir, tmp_path, monkeypatch):
    monkeypatch.setenv("AINOVEL_CONFIG_DIR", str(tmp_path / "cfg"))
    win = MainWindow(qapp)
    assert win.open_project(project_dir) is True
    yield win
    win.close()


def test_bible_edit_saves_and_validation_blocks_bad_entry(user_window, project_dir):
    page = user_window.bible_page
    user_window.show_page("bible")
    page.refresh()
    assert page.overview["counts"]["characters"] == 4
    assert page.overview["counts"]["rules"] == 5
    assert page.overview["counts"]["threads"] == 2

    assert page.select_category("characters")
    assert page.item_list.count() == 4
    page.item_list.setCurrentRow(0)
    payload = json.loads(page.editor.toPlainText())
    payload["status"] = "missing"
    payload["location"] = "城外义庄"
    page.editor.setPlainText(json.dumps(payload, ensure_ascii=False, indent=2))
    assert page.save_current() is True
    saved = bible_bridge.load_category(project_dir, "characters")[0]
    assert saved["status"] == "missing"
    assert saved["location"] == "城外义庄"

    # 去掉 name 应触发 ERROR，不写回
    payload.pop("name")
    page.editor.setPlainText(json.dumps(payload, ensure_ascii=False, indent=2))
    assert page.save_current() is False
    reloaded = bible_bridge.load_category(project_dir, "characters")[0]
    assert reloaded.get("name"), "校验失败时不能把坏数据写进 story_bible"

    # 关系：追加一条带变更历史的边，页面应显示历史条数
    relation = {
        "id": "REL-001", "from": "C-001", "to": "C-002", "type": "敌对",
        "polarity": -0.6, "intensity": 0.7,
        "history": [{"chapter": 2, "change": "试探", "cause": "檀香信"}],
    }
    ok, result = bible_bridge.save_entry(project_dir, "relations", -1, relation)
    assert ok is True
    assert not [item for item in result["issues"] if item.get("level") == "ERROR"]
    assert page.select_category("relations") is True
    assert page.item_list.count() == 1
    page.item_list.setCurrentRow(0)
    assert "关系变更历史 1 条" in page.info.text()
    assert "history" in page.editor.toPlainText()


def test_embedding_and_rerank_roles_drive_retrieval(project_dir, monkeypatch):
    config = user_config.default_config()
    config["roles"]["embedding"]["provider"] = "ollama"
    config["roles"]["embedding"]["base_url"] = "http://127.0.0.1:11434"
    config["roles"]["embedding"]["model"] = "nomic-embed-text"
    config["roles"]["reranker"]["provider"] = "hybrid"
    overrides = user_config.retrieval_overrides(config)
    assert overrides["embedding"]["provider"] == "repo"
    assert overrides["embedding"]["interface_format"] == "ollama"
    assert overrides["embedding"]["model"] == "nomic-embed-text"
    assert overrides["rerank"]["mode"] == "hybrid"

    # 成功路径：hash 嵌入 + hybrid 重排，索引应可用且不降级
    config["roles"]["embedding"]["provider"] = "hash"
    config["roles"]["embedding"]["model"] = "hash-256"
    overrides = user_config.retrieval_overrides(config)
    api.run(project_dir, chapters=[1], provider="mock", resume=False, retrieval=overrides)
    context = json.loads(open(os.path.join(project_dir, "drafts", "0001.context.json"),
                              encoding="utf-8").read())
    retrieval = context["retrieval"]
    assert retrieval["backend"] in ("local", "chroma"), retrieval
    assert retrieval["rerank"] == "hybrid"
    assert not retrieval["degraded"], retrieval["degraded"]

    # 失败路径：嵌入不可用必须回退关键词，不阻断生成
    def unavailable(_cfg):
        return None, {"provider": "broken"}, "forced_embed_failure"

    monkeypatch.setattr("ainovel.retrieval.index.build_embedder", unavailable)
    api.run(project_dir, chapters=[2], provider="mock", resume=False, retrieval=overrides)
    context = json.loads(open(os.path.join(project_dir, "drafts", "0002.context.json"),
                              encoding="utf-8").read())
    retrieval = context["retrieval"]
    assert retrieval["backend"] == "keyword"
    assert any("forced_embed_failure" in item for item in retrieval["degraded"])


def test_llm_reranker_falls_back_without_service():
    from ainovel.retrieval.rerank import LLMReranker

    hits = [
        {"text": "沈砚走进书房，烛火晃了一下。", "score": 0.9},
        {"text": "院子里落着雨。", "score": 0.2},
    ]
    reranker = LLMReranker({"base_url": "http://127.0.0.1:1", "model": "x", "timeout": 0.2})
    ranked = reranker.rerank("沈砚", hits, 2)
    assert len(ranked) == 2
    assert ranked[0]["text"].startswith("沈砚")


def test_launcher_script_syntax_and_guide():
    script = os.path.join(ROOT, "启动.command")
    assert os.path.isfile(script)
    assert os.access(script, os.X_OK), "启动.command 需要可执行权限"
    subprocess.run(["bash", "-n", script], check=True, capture_output=True, text=True)
    guide = open(os.path.join(ROOT, "使用说明.md"), encoding="utf-8").read()
    assert "LM Studio" in guide
    assert "Ollama" in guide
    assert "启动.command" in guide
