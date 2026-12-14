# tests/test_stages_rerun.py
# -*- coding: utf-8 -*-
"""验收点：六阶段走 architect 链路、产物 JSON 可编辑、单阶段可 force 重跑。"""

from __future__ import annotations

import json
import os

from ainovel import api
from ainovel.engine import stages
from ainovel.llm.mock import MockProvider
from ainovel.llm.router import RoleRouter
from ainovel.store.project import ProjectStore


def _read(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def test_all_six_stages_recorded_with_architect(project_dir, store):
    state = _read(os.path.join(project_dir, "outline", "stage_state.json"))
    assert set(stages.STAGES) <= set(state["stages"])
    for name in stages.STAGES:
        assert state["stages"][name]["source"] in ("llm", "deterministic", "existing")

    # mock architect 回显确定性 fallback，demo 内容保持稳定
    seed = store.outline_seed()
    assert seed["logline"]
    assert seed["source"] == "llm"

    chapters = store.chapter_plans()
    assert len(chapters) == 3
    assert chapters[1]["source"] == "llm"
    assert chapters[1]["goal"]


def test_force_rerun_only_rewrites_one_stage(project_dir, store):
    chapters_path = store.paths.chapters_json
    before_chapters = open(chapters_path, encoding="utf-8").read()
    before_state = _read(os.path.join(project_dir, "outline", "stage_state.json"))

    result = api.run_stage(project_dir, "seed", force=True, provider="mock")
    assert result["reused"] is False
    assert result["source"] == "llm"
    assert open(chapters_path, encoding="utf-8").read() == before_chapters, "重跑 seed 不能连带改章表"

    after_state = _read(os.path.join(project_dir, "outline", "stage_state.json"))
    assert after_state["stages"]["chapter_table"] == before_state["stages"]["chapter_table"]


def test_offline_rerun_uses_deterministic_templates(project_dir):
    result = api.run_stage(project_dir, "chapter_table", force=True, use_llm=False, chapters=4)
    assert result["reused"] is False
    assert result["source"] == "deterministic"
    assert result["chapters"] == 4

    plans = ProjectStore(project_dir).chapter_plans()
    assert len(plans) == 4
    assert all(plan["goal"] and plan["story_time"] for plan in plans.values())
    # 时间必须单调，避免时间倒退规则误报
    times = [plans[index]["story_time"] for index in sorted(plans)]
    from ainovel.quality.rules import parse_story_time

    parsed = [parse_story_time(item) for item in times]
    assert parsed == sorted(parsed)


def test_invalid_architect_output_falls_back(tmp_path):
    project = tmp_path / "bad-architect"
    api.create_project(str(project), chapters=3, words_per_chapter=300, provider="mock")
    store = ProjectStore(str(project))

    provider = MockProvider("mock", overrides={"architect": "这不是 JSON"})
    router = RoleRouter(
        {"schema_version": 1, "roles": {"architect": {"bindings": [
            {"name": "mock", "provider": "mock", "model": "mock", "local": True}
        ]}}},
        providers={"mock": provider},
    )
    result = stages.run_stage(store, "premise", force=True, router=router)
    assert result["source"] == "deterministic"
    assert any("architect_invalid_json" in note for note in result["degraded"])

    premise = store.outline_premise()
    assert premise["premise"]
    assert premise["source"] == "deterministic"


def test_products_are_editable_json(project_dir, store):
    # 手工改章表 JSON 后，读取层应立刻看到（可编辑）
    chapters_path = store.paths.chapters_json
    payload = _read(chapters_path)
    payload["chapters"][0]["title"] = "手工改过的标题"
    with open(chapters_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)

    assert store.chapter_plan(1)["title"] == "手工改过的标题"
