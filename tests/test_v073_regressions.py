# tests/test_v073_regressions.py
# -*- coding: utf-8 -*-
"""v0.7.3 回归：3B 官方自检「诚实失败」暴露的适配问题，全部离线验证。

1. 章表分批：模型每次只回 1 章也能凑齐 3 章，章号连续、无占位；
2. 人物别名归一：name/姓名/角色名/人物名/description 都认；
3. 阶段首次非法、重试成功 → attempt 1/2 留痕，最终 ok；
4. 每次 architect 调用的 prompt/原始返回/耗时落盘，失败报告指向 outline/raw；
5. 卷标题缺失有兜底并标 minor，目标句截断被修复；
6. 自检步骤同阶段只留一条最终状态；<7B 模型运行前提示分批耗时。
"""

from __future__ import annotations

import json
import os

import pytest

from ainovel import __version__, api, selftest
from ainovel.domain import LLMResponse
from ainovel.engine import stages
from ainovel.errors import ProjectError
from ainovel.llm.roles import mock_roles
from ainovel.llm.router import RoleRouter
from ainovel.store import bible
from ainovel.store.project import ProjectStore
from ainovel.util import read_json

NEUTRAL_SEED = "旧城账房在父亲死后接手账目，一封匿名信让旧案重新浮出水面。"
CHAPTERS = 3
WORDS = 500


# --------------------------------------------------------------------------- 夹具


class _ScriptedArchitect:
    """按 stage / 调用次数脚本化返回的 architect provider（离线）。"""

    name = "mock"

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def complete(self, binding, request):
        meta = dict(getattr(request, "meta", None) or {})
        self.calls.append({"stage": meta.get("stage"), "prompt": request.user, "meta": meta})
        payload = self.handler(meta, request.user, len(self.calls))
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        return LLMResponse(text=text, prompt_tokens=12, completion_tokens=24,
                           finish_reason="stop", model="scripted")


def _router(provider) -> RoleRouter:
    return RoleRouter(mock_roles("mock"), providers={"mock": provider})


def _new_project(tmp_path, name: str = "p") -> ProjectStore:
    path = tmp_path / name
    api.create_project(str(path), NEUTRAL_SEED, chapters=CHAPTERS,
                       words_per_chapter=WORDS, provider="mock", bootstrap=False)
    return ProjectStore(str(path))


def _chapter(index: int, **overrides) -> dict:
    row = {
        "chapter": index,
        "title": f"第{index}章 旧账",
        "goal": f"周牧在第 {index} 天查一页旧账",
        "conflict": "陈叔拦着不让看",
        "turn": "账页上多出一个名字",
        "hook": "门外多了一双湿鞋",
        "characters_involved": ["周牧", "陈叔"],
        "location": "华联大厦",
        "story_time": f"第{index * 2}日 黄昏",
        "word_target": WORDS,
    }
    row.update(overrides)
    return row


def _weak_handler(meta, prompt, call_no):
    """模拟 3B：每个阶段能回 JSON，但章表每次只给 1 章。"""
    stage = meta.get("stage")
    if stage == "seed":
        return {"logline": "周牧接手华联大厦旧账，发现少了一页。", "protagonist": "周牧",
                "desire": "查清旧账", "obstacle": "陈叔", "unique_setting": "旧账册",
                "risk_level": "low"}
    if stage == "premise":
        return {"premise": "周牧接手旧账，发现少了一页，账页背面有字。", "themes": ["信任"],
                "compass": "查到第一层真相", "tone": "冷硬"}
    if stage == "cast":
        return {"characters": [
            {"id": "C-001", "name": "周牧", "role": "protagonist", "status": "alive",
             "location": "华联大厦", "description": "账务经理。"},
            {"id": "C-002", "name": "陈叔", "role": "rival", "status": "alive",
             "location": "华联大厦", "description": "旧同事。"}]}
    if stage == "world":
        return {"rules": [{"id": "W-R001", "statement": "入夜只留一个门。", "type": "时间"}],
                "geography": [{"id": "W-G001", "name": "华联大厦", "description": "旧楼。"}]}
    if stage == "volume_outline":
        return {"volumes": [{"id": "V1", "title": "第一卷 旧账", "goal": "查旧账",
                             "chapter_range": [1, CHAPTERS], "status": "detailed"}],
                "arcs": [{"id": "A1", "volume_id": "V1", "goal": "查到第一层真相",
                          "chapter_range": [1, CHAPTERS], "status": "detailed"}]}
    if stage == "chapter_table":
        start = int(meta.get("chapter_start") or 1)
        return {"chapters": [_chapter(start)]}
    return {"ok": True}


def _run(store: ProjectStore, stage: str, provider, **kwargs):
    return stages.run_stage(store, stage, force=True, router=_router(provider),
                            chapters=CHAPTERS, words_per_chapter=WORDS, **kwargs)


def _raw_dir(store: ProjectStore) -> str:
    return os.path.join(store.paths.outline_dir, "raw")


# --------------------------------------------------------------------------- 1. 章表分批


def test_chunked_table_collects_one_chapter_per_call(tmp_path):
    """模型每次只回 1 章：整批两次不足后缩到单章，3 章全部凑齐且章号连续。"""
    store = _new_project(tmp_path)
    provider = _ScriptedArchitect(_weak_handler)
    for stage in ("seed", "premise", "cast", "world", "volume_outline"):
        _run(store, stage, provider)

    outcome = _run(store, "chapter_table", provider)

    assert outcome["source"] == "llm"
    assert outcome["chapters"] == CHAPTERS
    plans = store.outline().get("chapters") or []
    assert [int(plan["chapter"]) for plan in plans] == [1, 2, 3]
    assert [plan["title"] for plan in plans] == ["第1章 旧账", "第2章 旧账", "第3章 旧账"]
    assert all(plan.get("source") == "llm" for plan in plans)
    assert any("chapter_batch_incomplete" in note for note in outcome["degraded"])

    table_calls = [call for call in provider.calls if call["stage"] == "chapter_table"]
    # 整批 2 次 + 单章 3 次
    assert len(table_calls) == 5
    assert "写章表第 1–3 章" in table_calls[0]["prompt"]
    assert "只写第 1 章" in table_calls[2]["prompt"]
    # 不许出现内置 demo 人物/地点
    blob = json.dumps(plans, ensure_ascii=False)
    assert "沈砚" not in blob and "青石巷" not in blob


def test_chunked_table_reports_failed_chapter_without_placeholder(tmp_path):
    """模型永远只给第 1 章：第 2 章明确失败，且不写占位章。"""
    store = _new_project(tmp_path)

    def handler(meta, prompt, call_no):
        if meta.get("stage") == "chapter_table":
            return {"chapters": [_chapter(1)]}
        return _weak_handler(meta, prompt, call_no)

    provider = _ScriptedArchitect(handler)
    for stage in ("seed", "premise", "cast", "world", "volume_outline"):
        _run(store, stage, provider)

    with pytest.raises(ProjectError) as info:
        _run(store, "chapter_table", provider)
    message = str(info.value)
    assert "第 2 章生成失败" in message
    assert "outline/raw" in message
    assert not os.path.exists(store.paths.chapters_json)


def test_batches_follow_volumes_and_chunk_size(tmp_path):
    """120 章的书按卷分批，每批不超过 table_chunk_size，且不漏章。"""
    batches = stages._chapter_batches(
        120, {"volumes": [{"chapter_range": [1, 50]}, {"chapter_range": [51, 120]}]}, 3)
    assert all(end - start + 1 <= 3 for start, end, _volume in batches)
    assert batches[0][0] == 1 and batches[-1][1] == 120
    assert {volume for _start, _end, volume in batches} == {1, 2}
    covered = [chapter for start, end, _volume in batches for chapter in range(start, end + 1)]
    assert covered == list(range(1, 121))

    store = _new_project(tmp_path)
    assert stages._table_chunk_size(store, 1) == 1
    assert stages._table_chunk_size(store) == 3


# --------------------------------------------------------------------------- 2. 人物别名
def test_cast_name_aliases_normalized(tmp_path):
    """5 条人物只有 1 条有 name，其余靠「角色名/人物名/description」归一为真实姓名。"""
    store = _new_project(tmp_path)

    def handler(meta, prompt, call_no):
        if meta.get("stage") == "cast":
            return {"characters": [
                {"id": "C-001", "name": "周牧", "role": "protagonist",
                 "description": "账务经理，三十岁。"},
                {"id": "C-002", "角色名": "陈默", "role": "rival",
                 "description": "旧同事。"},
                {"id": "C-003", "description": "林晚，华联大厦前台，二十七岁。",
                 "role": "ally"},
                {"id": "C-004", "人物名": "赵一鸣", "description": "保安队长。"},
                {"id": "C-005", "description": "姓名：孙可，负责档案室。", "role": "ally"},
            ]}
        return _weak_handler(meta, prompt, call_no)

    outcome = _run(store, "cast", _ScriptedArchitect(handler))

    docs = bible.load_bible_docs(store.root)
    names = [item["name"] for item in docs["characters"]["characters"]]
    assert set(names) == {"周牧", "陈默", "林晚", "赵一鸣", "孙可"}
    assert outcome["source"] == "llm"
    assert any("name_from_description" in note for note in outcome["degraded"])


# --------------------------------------------------------------------------- 3. 重试留痕


def test_stage_retry_records_attempt_1_and_2(tmp_path):
    """cast 首次只给缺名条目 → 同模型简化提示重试成功，attempt 1/2 都留痕。"""
    store = _new_project(tmp_path)
    seen = {"cast": 0}

    def handler(meta, prompt, call_no):
        if meta.get("stage") == "cast":
            seen["cast"] += 1
            if seen["cast"] == 1:
                return {"characters": [{"id": "C-001", "role": "protagonist"}]}
            return {"characters": [
                {"id": "C-001", "name": "周牧", "role": "protagonist", "description": "账务经理。"},
                {"id": "C-002", "name": "陈叔", "role": "rival", "description": "旧同事。"}]}
        return _weak_handler(meta, prompt, call_no)

    outcome = _run(store, "cast", _ScriptedArchitect(handler))

    assert outcome["source"] == "llm"
    assert outcome["attempts"] == 2
    raw = _raw_dir(store)
    files = sorted(os.listdir(raw))
    assert files == ["cast_attempt1.json", "cast_attempt2.json"]
    first = read_json(os.path.join(raw, "cast_attempt1.json"), {})
    second = read_json(os.path.join(raw, "cast_attempt2.json"), {})
    assert first["attempt"] == 1 and first["ok"] is False
    assert second["attempt"] == 2 and second["ok"] is True
    assert "architect_cast_incomplete" in outcome["degraded"]
    state = read_json(os.path.join(store.paths.outline_dir, "stage_state.json"), {})
    assert state["stages"]["cast"]["attempts"] == 2
    assert state["stages"]["cast"]["source"] == "llm"


# --------------------------------------------------------------------------- 4. 原始输出落盘


def test_raw_output_saved_for_every_stage(tmp_path):
    """每个阶段都有 prompt、原始返回、attempt、耗时；章表多次调用各自留文件。"""
    store = _new_project(tmp_path)
    provider = _ScriptedArchitect(_weak_handler)
    for stage in ("seed", "premise", "cast", "world", "volume_outline", "chapter_table"):
        _run(store, stage, provider)

    raw = _raw_dir(store)
    for stage in ("seed", "premise", "cast", "world", "volume_outline"):
        path = os.path.join(raw, f"{stage}_attempt1.json")
        data = read_json(path, {})
        assert data.get("prompt"), stage
        assert data.get("raw"), stage
        assert data.get("attempt") == 1
        assert isinstance(data.get("elapsed_ms"), int)
        assert data.get("created_at")
        assert data.get("ok") is True
    table_files = sorted(name for name in os.listdir(raw)
                         if name.startswith("chapter_table_attempt"))
    assert len(table_files) == 5
    # 原始返回真的是模型原样输出（未解析）
    first_table = read_json(os.path.join(raw, "chapter_table_attempt1.json"), {})
    assert isinstance(first_table.get("raw"), str)
    assert "chapters" in first_table["raw"]
    # 失败报告不再指向空的 drafts/audit，而是原始输出目录
    assert "outline/raw" in selftest.failure_hint("pipeline")


# --------------------------------------------------------------------------- 5. 分卷兜底


def test_volume_title_fallback_and_goal_repair(tmp_path):
    """卷标题缺失用兜底并标 minor；目标句截断被修复成完整句。"""
    store = _new_project(tmp_path)

    def handler(meta, prompt, call_no):
        if meta.get("stage") == "volume_outline":
            return {"volumes": [{"id": "V1", "goal": "查清旧案背后的",
                                 "chapter_range": [1, CHAPTERS], "status": "detailed"}],
                    "arcs": [{"id": "A1", "volume_id": "V1", "goal": "查到第一层真相",
                              "chapter_range": [1, CHAPTERS], "status": "detailed"}]}
        return _weak_handler(meta, prompt, call_no)

    outcome = _run(store, "volume_outline", _ScriptedArchitect(handler))

    volumes = store.outline_volumes().get("volumes") or []
    assert volumes, outcome
    volume = volumes[0]
    assert volume["title"].strip()
    assert not stages._looks_truncated(volume["title"])
    assert any("title_fallback:minor" in note for note in outcome["degraded"])
    assert any(("goal_repaired" in note or "goal_truncated" in note)
               for note in outcome["degraded"])
    assert not stages._looks_truncated(volume["goal"])
    assert outcome["source"] == "llm"


# --------------------------------------------------------------------------- 6. 步骤与弱模型提示


def test_selftest_steps_unique_and_weak_model_hint(tmp_path):
    """steps 同阶段只有一条最终状态；<7B 模型运行前提示章表分批。"""
    result = selftest.run_selftest(
        str(tmp_path / "project"), provider="mock", model="qwen2.5-3b",
        chapters=CHAPTERS, out_dir=str(tmp_path / "out"), words_per_chapter=400,
    )
    names = [step["name"] for step in result["steps"]]
    assert len(names) == len(set(names))
    assert "阶段·chapter_table" in names
    assert any("1–3 章分批" in warning for warning in result.get("warnings") or [])
    assert result["raw_dir"].endswith(os.path.join("outline", "raw"))


def test_version_is_0_7_3():
    from desktop import __version__ as desktop_version

    assert __version__ == "0.7.3"
    assert desktop_version == "0.7.3"
