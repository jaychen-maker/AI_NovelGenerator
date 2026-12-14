# tests/test_context_budget.py
# -*- coding: utf-8 -*-
"""验收点：上下文预算不裁 P0/P1，裁剪有 manifest 记录。"""

from __future__ import annotations

from ainovel.context.assembler import build_context
from ainovel.llm.budget import Budget


def _big_previous_chapter(store):
    chapter = 2
    text = "\n\n".join("雨水顺着瓦当落下来，沈砚把账册翻到最后一页，指腹压住那行小字。" * 8
                       for _ in range(40))
    with open(store.paths.final_md(chapter), "w", encoding="utf-8") as f:
        f.write(text + "\n")
    # 写一个很长的 L0 摘要，逼出裁剪
    from ainovel.store import summaries

    summaries.write_l0(store, chapter, {"summary": "沈砚核对账册并发现檀香线索。" * 400,
                                        "events": [], "open_threads": []}, overwrite=True)


def test_budget_never_trims_p0_p1(store):
    _big_previous_chapter(store)
    small = Budget(window=6000, reserved_output=1000, safety_ratio=0.05, target_ratio=0.85)
    pack = build_context(store, 3, budget=small)

    for name in ("style", "task", "hard_facts"):
        section = pack.section(name)
        assert section is not None, name
        assert section.tokens > 0
        assert section.trimmed is False, f"{name} 不应被裁剪（P0/P1 固定）"

    # 非关键分区被裁或丢弃，且都有记录
    dropped_names = {item["name"] for item in pack.dropped}
    trimmed = {s.name for s in pack.sections if s.trimmed}
    assert dropped_names or trimmed, "预算不足时必须裁 retrieved/far/mid/near"
    assert not ({"style", "task", "hard_facts"} & dropped_names)

    manifest = pack.manifest()
    assert manifest["budget"]["target"] == small.target
    assert manifest["total_tokens"] == pack.total_tokens
    assert any(s["name"] == "hard_facts" and s["pinned"] for s in manifest["sections"])
    assert pack.total_tokens <= small.target or pack.over_budget


def test_manifest_records_sources_and_dropped(store):
    _big_previous_chapter(store)
    small = Budget(window=5000, reserved_output=800)
    pack = build_context(store, 3, budget=small)
    manifest = pack.manifest()
    assert isinstance(manifest["sections"], list)
    assert all("tokens" in s and "priority" in s for s in manifest["sections"])
    if pack.dropped:
        assert all("reason" in item for item in pack.dropped)


def test_over_budget_is_flagged_not_crashing(store):
    _big_previous_chapter(store)
    tiny = Budget(window=1500, reserved_output=600, target_ratio=0.5)
    pack = build_context(store, 3, budget=tiny)
    assert pack.over_budget is True
    assert pack.section("style").tokens > 0
    assert pack.section("task").tokens > 0
    assert any("over_budget" in note for note in pack.degraded)
