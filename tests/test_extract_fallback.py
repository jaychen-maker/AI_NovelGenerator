# tests/test_extract_fallback.py
# -*- coding: utf-8 -*-
"""验收点：delta schema 失败回退确定性抽取，且绝不写坏账本。"""

from __future__ import annotations

import json

from conftest import make_runner
from ainovel.engine.extract import (
    DeltaExtractor,
    deterministic_delta,
    validate_extraction,
)
from ainovel.llm.mock import MockProvider
from ainovel.store import bible
from ainovel.util import read_json


def test_normal_extraction_is_llm_sourced(store):
    runner, _provider, _router = make_runner(store)
    runner.run(1)
    state = store.chapter_state(1)
    assert state["steps"]["commit"]["extract_source"] == "llm"
    delta = read_json(bible.delta_path(store.root, 1), {})
    assert delta["source"] == "llm"
    assert [i for i in bible.validate_delta(delta) if i.get("level") == "ERROR"] == []


def test_schema_invalid_falls_back_and_keeps_ledger_valid(store):
    provider = MockProvider("mock", overrides={"extract": json.dumps({
        "chapter": 1,
        "events": "不是数组",
        "state_changes": [{"char": "C-999", "field": "不存在的字段", "to": "x"}],
        "l0": {},
    }, ensure_ascii=False)})
    runner, _provider, _router = make_runner(store, provider=provider)
    result = runner.run(1)

    assert result.committed is True
    state = store.chapter_state(1)
    assert state["steps"]["commit"]["extract_source"] == "fallback"
    assert any("extract_fallback" in note for note in result.degraded)

    delta = read_json(bible.delta_path(store.root, 1), {})
    assert delta["source"] == "fallback"
    assert [i for i in bible.validate_delta(delta) if i.get("level") == "ERROR"] == []
    assert delta["fallback_reason"]

    # 账本投影仍然可用，且没有写入非法字段
    projection = bible.project_state(store.root, 1)
    assert projection["events"]
    for char in projection["characters"].values():
        assert "不存在的字段" not in char


def test_extractor_retries_then_falls_back():
    calls = []

    def call(role, task, system, user, **kwargs):
        calls.append(user)
        return type("R", (), {"text": "不是 JSON"})()

    plan = {"chapter": 2, "goal": "查木箱", "characters_involved": ["C-001"],
            "location": "柴房", "foreshadow_ops": []}
    projection = {"characters": {"C-001": {"id": "C-001", "name": "沈砚"}}, "threads": {}}
    outcome = DeltaExtractor(call, retries=1).run(2, "正文", plan, projection)

    assert len(calls) == 2, "schema 失败必须重试一次"
    assert outcome.source == "fallback"
    assert outcome.delta["chapter"] == 2
    assert outcome.delta["source"] == "fallback"


def test_validate_extraction_rejects_bad_fields(store):
    projection = bible.project_state(store.root, 0)
    data = {
        "chapter": 1,
        "events": [{"summary": "事件"}],
        "state_changes": [{"char": "C-001", "field": "inventory", "to": [], "evidence": ""}],
        "threads": {"advanced": [{"id": "T-404", "evidence": ""}]},
        "l0": {"summary": ""},
    }
    problems = validate_extraction(data, chapter=1, projection=projection)
    assert any("白名单" in item for item in problems)
    assert any("evidence" in item for item in problems)
    assert any("T-404" in item for item in problems)
    assert any("l0.summary" in item for item in problems)


def test_deterministic_delta_only_uses_plan_facts(store):
    projection = bible.project_state(store.root, 0)
    plan = store.chapter_plan(1)
    delta = deterministic_delta(1, plan, projection)
    assert delta["chapter"] == 1
    assert delta["source"] == "fallback"
    assert delta["events"] and delta["events"][0]["location"] == plan["location"]
    assert [i for i in bible.validate_delta(delta) if i.get("level") == "ERROR"] == []
