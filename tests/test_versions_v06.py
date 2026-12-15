# tests/test_versions_v06.py
# -*- coding: utf-8 -*-
"""v0.6：版本历史、段级 diff、span 修订、评审合并、真实流式 provider。"""

from __future__ import annotations

import json
import os

import pytest

from ainovel import api
from ainovel.domain import LLMRequest, LLMResponse, ModelBinding
from ainovel.engine.chapter import ChapterRunner
from ainovel.llm.mock import MockProvider
from ainovel.llm.providers import OllamaProvider, OpenAICompatibleProvider
from ainovel.llm.roles import mock_roles
from ainovel.llm.router import ChapterPolicyLock, RoleRouter
from ainovel.quality.merge import merge_issues
from ainovel.quality.reviser import apply_span_revision
from ainovel.store import versions
from ainovel.store.journal import Journal
from ainovel.util import read_text


# --------------------------------------------------------------------------- 版本历史


def test_engine_records_draft_and_final_versions(project_dir):
    api.run(project_dir, chapters=[1], provider="mock")
    rows = versions.list_versions(project_dir, 1)
    kinds = {row["kind"] for row in rows}
    assert "draft" in kinds
    assert "final" in kinds

    final_text = read_text(os.path.join(project_dir, "chapters", "0001.md")).strip()
    latest_final = versions.latest_version(project_dir, 1, "final")
    assert latest_final["text"] == final_text
    assert latest_final["hash"]
    assert rows[0]["kind"] == "final", "最新版本应排在最前"

    summary = versions.chapter_summary(project_dir, 1)
    assert summary["total"] == len(rows)
    assert summary["counts"]["final"] >= 1


def test_diff_paragraphs_detects_insert_and_replace():
    old = "第一段。\n\n第二段。\n\n第三段。"
    new = "第一段。\n\n第二段改。\n\n第三段。\n\n新增段。"
    ops = versions.diff_paragraphs(old, new)
    stats = versions.diff_stats(ops)
    tags = {op["op"] for op in ops}
    assert "replace" in tags
    assert "insert" in tags
    assert stats["changed"] >= 1
    assert stats["added"] >= 1
    assert stats["unchanged"] >= 1


def test_restore_creates_branch_without_deleting_original(project_dir):
    api.run(project_dir, chapters=[1], provider="mock")
    rows = versions.list_versions(project_dir, 1)
    draft = next(row for row in rows if row["kind"] == "draft")
    draft_text = versions.load_version(project_dir, 1, draft["id"])["text"]
    final_path = os.path.join(project_dir, "chapters", "0001.md")
    final_before = read_text(final_path)

    created = versions.restore_as_branch(project_dir, 1, draft["id"])

    assert created["kind"] == "branch"
    assert created["parent"] == draft["id"]
    assert created["branch"] == f"restore-{draft['id']}"
    assert created["text"] == draft_text
    assert read_text(final_path) == final_before, "恢复分支不能改动终稿文件"

    after = versions.list_versions(project_dir, 1)
    assert len(after) == len(rows) + 1
    ids = {row["id"] for row in after}
    assert draft["id"] in ids, "旧版本必须保留"
    assert created["id"] in ids


# --------------------------------------------------------------------------- span 修订


def test_apply_span_revision_only_replaces_span():
    text = "他把伞靠在墙边。"
    new_text, replaced = apply_span_revision(text, [2, 3], "雨伞")
    assert replaced is True
    assert new_text == "他把雨伞靠在墙边。"

    same, changed = apply_span_revision(text, [2, 3], "伞")
    assert changed is False and same == text

    bad, ok = apply_span_revision(text, [0, 99], "x")
    assert ok is False and bad == text

    empty, ok = apply_span_revision(text, None, "x")
    assert ok is False and empty == text


# --------------------------------------------------------------------------- 评审合并 / 降级


def test_merge_issues_dedupes_reviewer_and_sorts_by_severity():
    rule_items = [{
        "chapter": 1, "paragraph": 0, "code": "style.same_subject_run",
        "kind": "style", "severity": "major",
        "message": "连续 3 句以「他」开头",
    }]
    review_items = [
        {
            "chapter": 1, "paragraph": 0, "code": "reviewer.logic",
            "kind": "reviewer", "severity": "blocker",
            "message": "连续3句以他开头",
        },
        {
            "chapter": 1, "paragraph": 2, "code": "reviewer.pov",
            "kind": "reviewer", "severity": "minor",
            "message": "视角漂移",
        },
    ]
    merged = merge_issues(rule_items, review_items)
    assert len(merged) == 2, "同章同段同义消息应去重"
    assert merged[0]["code"] == "style.same_subject_run", "重复时以规则结果为准"
    assert merged[1]["code"] == "reviewer.pov"
    assert [row["severity"] for row in merged] == ["major", "minor"]


def test_review_llm_parses_issues_and_degrades(store):
    provider = MockProvider("mock", reviewer_issues=[{
        "type": "logic", "severity": "major", "message": "人物动机突变",
        "paragraph": 0, "evidence": "他忽然笑了", "suggestion": "补一句铺垫",
    }])
    journal = Journal(store)
    router = RoleRouter(mock_roles("mock"), providers={"mock": provider}, journal=journal,
                        policy_lock=ChapterPolicyLock())
    runner = ChapterRunner(store, router, journal, policy_lock=ChapterPolicyLock())

    issues, degraded = runner.review_llm(1, "第一段。\n\n第二段。")
    assert not degraded
    assert issues and issues[0].code == "reviewer.logic"
    assert issues[0].paragraph == 0

    failing = MockProvider("mock", failures={"audit": "network"})
    router2 = RoleRouter(mock_roles("mock"), providers={"mock": failing},
                         journal=Journal(store), policy_lock=ChapterPolicyLock())
    runner2 = ChapterRunner(store, router2, Journal(store), policy_lock=ChapterPolicyLock())
    issues2, degraded2 = runner2.review_llm(1, "第一段。")
    assert issues2 == []
    assert any("audit_degraded" in item for item in degraded2)


# --------------------------------------------------------------------------- 真实流式 provider


class FakeResponse:
    def __init__(self, lines):
        self._lines = list(lines)

    def __iter__(self):
        return iter(self._lines)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _sse(payload: dict) -> bytes:
    return ("data: " + json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


def _binding(provider: str = "openai_compatible") -> ModelBinding:
    return ModelBinding(name="test", provider=provider, model="test-model",
                        base_url="http://127.0.0.1:1/v1", local=True)


def _request() -> LLMRequest:
    return LLMRequest(role="writer", task="draft", system="系统", user="写一段")


def test_openai_stream_parses_sse(monkeypatch):
    lines = [
        _sse({"choices": [{"delta": {"content": "雨"}}]}),
        _sse({"choices": [{"delta": {"content": "停了"}}]}),
        _sse({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
        b"data: [DONE]\n",
    ]
    monkeypatch.setattr(
        "ainovel.llm.providers.urllib.request.urlopen",
        lambda request, timeout=None: FakeResponse(lines),
    )
    chunks = []
    response = OpenAICompatibleProvider().stream_complete(
        _binding(), _request(), on_chunk=chunks.append,
    )
    assert chunks == ["雨", "停了"]
    assert response.text == "雨停了"
    assert response.finish_reason == "stop"


def test_openai_stream_stops_and_keeps_partial(monkeypatch):
    lines = [
        _sse({"choices": [{"delta": {"content": "第一段"}}]}),
        _sse({"choices": [{"delta": {"content": "第二段"}}]}),
        _sse({"choices": [{"delta": {"content": "第三段"}}]}),
        b"data: [DONE]\n",
    ]
    monkeypatch.setattr(
        "ainovel.llm.providers.urllib.request.urlopen",
        lambda request, timeout=None: FakeResponse(lines),
    )
    counter = {"n": 0}

    def should_stop() -> bool:
        counter["n"] += 1
        return counter["n"] > 1

    chunks = []
    response = OpenAICompatibleProvider().stream_complete(
        _binding(), _request(), on_chunk=chunks.append, should_stop=should_stop,
    )
    assert response.finish_reason == "stopped"
    assert response.text == "第一段"
    assert chunks == ["第一段"]


def test_ollama_stream_reads_jsonl(monkeypatch):
    lines = [
        (json.dumps({"message": {"content": "雨"}, "done": False}) + "\n").encode("utf-8"),
        (json.dumps({"message": {"content": "停了"}, "done": True,
                     "done_reason": "stop", "prompt_eval_count": 11, "eval_count": 2})
         + "\n").encode("utf-8"),
    ]
    monkeypatch.setattr(
        "ainovel.llm.providers.urllib.request.urlopen",
        lambda request, timeout=None: FakeResponse(lines),
    )
    chunks = []
    response = OllamaProvider().stream_complete(
        _binding("ollama"), _request(), on_chunk=chunks.append,
    )
    assert chunks == ["雨", "停了"]
    assert response.text == "雨停了"
    assert response.prompt_tokens == 11
    assert response.completion_tokens == 2


def test_stream_response_failure_is_translated(monkeypatch):
    from ainovel.errors import LLMError

    def boom(request, timeout=None):
        raise OSError("connection refused")

    monkeypatch.setattr("ainovel.llm.providers.urllib.request.urlopen", boom)
    with pytest.raises(LLMError):
        OpenAICompatibleProvider().stream_complete(_binding(), _request())
