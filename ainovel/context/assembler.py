# ainovel/context/assembler.py
# -*- coding: utf-8 -*-
"""按 P0–P4 装配本章 ContextPack。

| 分区 | 内容 | 可裁 |
|---|---|---|
| P0 style | 文风档案、去 AI 味规则 | 否 |
| P0 task | 本章任务、plan、字数 | 否 |
| P1 hard_facts | 出场人物状态卡、地点/硬规则、活跃伏笔、时间线 | 否 |
| P2 near | 前 2–3 章 L0 + 上一章结尾原文 | 先缩原文再减摘要 |
| P3 mid | L1 五章块摘要 | 是 |
| P3 far | 卷摘要 + 指南针 | 是 |
| P4 retrieved | 检索召回（v0.1 为关键词索引占位） | 先裁 |
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from ..domain import ContextPack, ContextSection
from ..llm.budget import Budget, TRIM_ORDER
from ..store import bible, summaries
from ..store.project import ProjectStore
from ..util import estimate_tokens, read_text, truncate_to_tokens


def _fmt_character(char: Dict[str, Any], relations: List[Dict[str, Any]]) -> str:
    name = char.get("name") or char.get("id")
    pieces = [f"- {name}（{char.get('id')}）"]
    status_map = {"alive": "在世", "dead": "已死亡", "missing": "失踪", "unknown": "状态未明"}
    pieces.append(f"状态：{status_map.get(char.get('status'), char.get('status') or '未知')}")
    if char.get("location"):
        pieces.append(f"位置：{char['location']}")
    if char.get("body_state"):
        pieces.append(f"身体：{char['body_state']}")
    if char.get("psychology"):
        pieces.append(f"心理：{char['psychology']}")
    if char.get("description"):
        pieces.append(f"简介：{char['description']}")
    inventory = char.get("inventory") or []
    if inventory:
        items = "、".join(
            f"{item.get('item')}({item.get('state') or '正常'})" for item in inventory if item.get("item")
        )
        if items:
            pieces.append(f"持有：{items}")
    related = [r for r in relations if r.get("from") == char.get("id")]
    if related:
        rel_text = "；".join(
            f"{r.get('type')} {r.get('polarity')}" for r in related[:3]
        )
        pieces.append(f"关系：{rel_text}")
    return "｜".join(pieces)


def _character_index(projection: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    index: Dict[str, Dict[str, Any]] = {}
    for char_id, char in (projection.get("characters") or {}).items():
        index[char_id] = char
        if char.get("name"):
            index.setdefault(char["name"], char)
        for alias in char.get("aliases") or []:
            index.setdefault(alias, char)
    return index


def resolve_cast(plan: Dict[str, Any], projection: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把章表里的 characters_involved（id 或姓名）解析成人物档案。"""
    index = _character_index(projection)
    names = plan.get("characters_involved") or plan.get("cast") or []
    resolved: List[Dict[str, Any]] = []
    seen = set()
    for item in names:
        key = item if isinstance(item, str) else str(item.get("id") or item.get("name") or "")
        char = index.get(key)
        if char and char.get("id") not in seen:
            seen.add(char.get("id"))
            resolved.append(char)
    pov = plan.get("pov")
    if pov:
        char = index.get(pov)
        if char and char.get("id") not in seen:
            resolved.insert(0, char)
            seen.add(char.get("id"))
    return resolved


def _style_text(profile: Dict[str, Any]) -> str:
    if not profile:
        return ""
    lines = []
    if profile.get("pov"):
        lines.append(f"视角：{profile['pov']}；时态：{profile.get('tense') or '过去时'}")
    if profile.get("register"):
        lines.append(f"文风：{profile['register']}")
    if profile.get("voice_notes"):
        lines.append(f"语感要求：{profile['voice_notes']}")
    banned = profile.get("banned_words") or []
    if banned:
        lines.append("全章禁用词（一个都不许出现）：" + "、".join(banned))
    connectors = profile.get("banned_connectors") or []
    if connectors:
        lines.append("禁用说明文连接词：" + "、".join(connectors))
    lines.append(
        f"句法：平均句长 ≤ {profile.get('max_avg_sentence_len', 34)} 字；"
        f"短句（≤{profile.get('short_sentence_len', 12)} 字）占比 ≥ "
        f"{int(float(profile.get('min_short_sentence_ratio', 0.15)) * 100)}%；"
        f"每段至少一个短句。"
    )
    lines.append(
        f"比喻：每千字不超过 {profile.get('max_metaphor_per_1000', 3)} 处，且不用于写心情；"
        "同一比喻对象全章只用一次。"
    )
    lines.append("限制：一段内不连续三句以人名或「他/她」开头；不用神态加说话的写法超过两处。")
    lines.append("章末：最后一句停在具体动作或台词上，不写总结抒情，不预告下一章。")
    return "\n".join(lines)


def _task_text(plan: Dict[str, Any], chapter: int, *, guidance: str = "",
               beats: Optional[List[Dict[str, Any]]] = None, word_target: int = 1500) -> str:
    lines = [f"第 {chapter} 章《{plan.get('title') or '未命名'}》"]
    fields = (
        ("本章目标", plan.get("goal")),
        ("核心冲突", plan.get("conflict")),
        ("本章转折", plan.get("turn")),
        ("章末钩子", plan.get("hook")),
        ("地点", plan.get("location")),
        ("故事时间", plan.get("story_time")),
        ("视角人物", plan.get("pov")),
    )
    for label, value in fields:
        if value:
            lines.append(f"{label}：{value}")
    cast = plan.get("characters_involved") or []
    if cast:
        lines.append("出场人物：" + "、".join(str(c) for c in cast))
    key_items = plan.get("key_items") or []
    if key_items:
        lines.append("关键道具：" + "、".join(str(i) for i in key_items))
    lines.append(f"字数目标：{word_target} 字（允许 ±15%）")
    if beats:
        lines.append("本章节拍：")
        for idx, beat in enumerate(beats, 1):
            if isinstance(beat, dict):
                text = "；".join(str(beat.get(k)) for k in ("goal", "action", "turn") if beat.get(k))
            else:
                text = str(beat)
            lines.append(f"{idx}. {text}")
    if guidance:
        lines.append(f"用户指导（优先级最高）：{guidance.strip()}")
    return "\n".join(lines)


def _identity_of(char: Dict[str, Any]) -> str:
    """人物身份短句：优先描述首句（职业/身份），其次中文 role，最后地点。"""
    role = str(char.get("role") or "").strip()
    description = str(char.get("description") or "").strip()
    head = re.split(r"[，。；、,;]", description)[0].strip() if description else ""
    identity = head if head and len(head) <= 18 else ""
    if not identity and role and re.search(r"[\u4e00-\u9fa5]", role):
        identity = role
    location = str(char.get("location") or "").strip()
    if identity and location:
        return f"{identity}（{location}）"
    return identity or location or "身份未给出"


def _hard_facts_text(
    plan: Dict[str, Any],
    projection: Dict[str, Any],
    chapter: int,
) -> str:
    cast = resolve_cast(plan, projection)
    relations = projection.get("relations") or []
    blocks: List[str] = []
    if cast:
        blocks.append("【出场人物当前状态（截至上一章）】")
        blocks.extend(_fmt_character(char, relations) for char in cast)
        # v0.7.5：身份硬事实，防止小模型给人物换职业/发明未给出的称谓
        blocks.append("【身份硬事实（不可更改）】")
        blocks.extend(f"- {char.get('name') or char.get('id')} = {_identity_of(char)}"
                      for char in cast)
        blocks.append("不得改变任何人物的身份或职业；不得使用本块未给出的称谓"
                      "（如「X师傅」「X先生」「X女士」「X老板」）。")

    location = plan.get("location")
    geography = (projection.get("world") or {}).get("geography") or []
    if location:
        matched = [g for g in geography if g.get("name") and (g["name"] in location or location in g["name"])]
        if matched:
            blocks.append("【地点】")
            blocks.extend(f"- {g.get('name')}：{g.get('description', '')}" for g in matched)

    rules = [r for r in ((projection.get("world") or {}).get("rules") or []) if r.get("hard")]
    if rules:
        blocks.append("【硬规则（不可违背）】")
        for rule in rules[:8]:
            blocks.append(f"- [{rule.get('id')}] {rule.get('statement')}")

    threads = [t for t in (projection.get("threads") or {}).values() if t.get("status") in ("open", "advanced")]
    if threads:
        def due_key(thread: Dict[str, Any]) -> int:
            due = thread.get("due") or [None, None]
            return int(due[1]) if isinstance(due, list) and due and due[1] else 10 ** 6

        threads.sort(key=due_key)
        urgent = [t for t in threads if due_key(t) <= chapter + 10]
        if urgent:
            blocks.append("【进行中的伏笔（按到期临近排序）】")
            for thread in urgent[:8]:
                due = thread.get("due") or [None, None]
                due_text = f"{due[0]}–{due[1]} 章" if isinstance(due, list) and due[0] else "未定"
                blocks.append(
                    f"- {thread.get('id')}《{thread.get('title')}》状态 {thread.get('status')}，应收于 {due_text}"
                )

    events = (projection.get("events") or [])[-3:]
    if events:
        blocks.append("【最近事件】")
        for event in events:
            summary = event.get("summary") or event.get("title") or ""
            if summary:
                blocks.append(f"- 第{event.get('chapter')}章：{summary}")
    return "\n".join(blocks)


def _near_text(store: ProjectStore, chapter: int) -> str:
    blocks: List[str] = []
    summaries_text: List[str] = []
    for prev in range(max(1, chapter - 3), chapter):
        l0 = summaries.read_l0(store, prev)
        if l0 and l0.get("summary"):
            summaries_text.append(f"第{prev}章：{str(l0['summary']).strip()}")
    if summaries_text:
        blocks.append("【前章摘要】")
        blocks.extend(summaries_text)
    if chapter > 1:
        prev_text = read_text(store.paths.final_md(chapter - 1)).strip()
        if prev_text:
            tail = prev_text[-1200:]
            blocks.append("【上一章结尾原文】\n" + tail)
    return "\n".join(blocks)


def _mid_text(store: ProjectStore, chapter: int) -> str:
    blocks: List[str] = []
    l2 = summaries.read_l2(store, chapter - 1)
    if l2:
        lines = [f"【第{l2.get('range', ['', ''])[0]}–{l2.get('range', ['', ''])[1]}章块摘要（L2）】"]
        if l2.get("summary"):
            lines.append(str(l2["summary"]).strip())
        if l2.get("open_threads"):
            lines.append("未回收线索：" + "；".join(str(t) for t in l2["open_threads"][:8]))
        blocks.append("\n".join(lines))
    l1 = summaries.read_l1(store, chapter - 1)
    if l1:
        lines = [f"【第{l1.get('range', ['', ''])[0]}–{l1.get('range', ['', ''])[1]}章块摘要（L1）】"]
        if l1.get("summary"):
            lines.append(str(l1["summary"]).strip())
        threads = l1.get("open_threads") or []
        if threads:
            lines.append("未回收线索：" + "；".join(str(t) for t in threads[:8]))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _far_text(store: ProjectStore, chapter: int) -> str:
    lines: List[str] = []
    premise = store.outline_premise()
    if premise:
        if premise.get("logline"):
            lines.append(f"故事一句话：{premise['logline']}")
        if premise.get("compass"):
            lines.append(f"终局方向：{premise['compass']}")
        themes = premise.get("themes") or []
        if themes:
            lines.append("主题：" + "、".join(str(t) for t in themes))
    volumes = store.outline_volumes()
    for volume in (volumes.get("volumes") or [])[:1]:
        if volume.get("goal"):
            lines.append(f"卷目标（{volume.get('title') or ''}）：{volume['goal']}")
    l3 = summaries.read_l3(store, max(1, chapter - 1), volumes)
    if l3:
        lines.append(f"【卷摘要（L3·{l3.get('volume', {}).get('title') or ''}）】")
        if l3.get("summary"):
            lines.append(str(l3["summary"]).strip())
        if l3.get("open_threads"):
            lines.append("卷内未回收：" + "；".join(str(t) for t in l3["open_threads"][:8]))
    return "\n".join(lines)


def _retrieved_text(retrieval: Optional[List[Dict[str, Any]]]) -> str:
    if not retrieval:
        return ""
    lines = ["【检索召回片段（按相关度）】"]
    for item in retrieval:
        source = item.get("source") or item.get("chapter") or ""
        kind = item.get("type") or "chapter"
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        suffix = f"·{kind}" if kind else ""
        lines.append(f"- ({source}{suffix}) {text}")
    return "\n".join(lines) if len(lines) > 1 else ""


def _trim_section(section: ContextSection, max_tokens: int) -> None:
    new_text = truncate_to_tokens(section.text, max_tokens)
    if new_text != section.text:
        section.text = new_text
        section.trimmed = True

    section.tokens = estimate_tokens(section.text)


def build_context(
    store: ProjectStore,
    chapter: int,
    *,
    budget: Optional[Budget] = None,
    plan: Optional[Dict[str, Any]] = None,
    guidance: str = "",
    beats: Optional[List[Dict[str, Any]]] = None,
    word_target: Optional[int] = None,
    retrieval: Optional[List[Dict[str, Any]]] = None,
) -> ContextPack:
    settings = store.settings()
    budget = budget or Budget.from_settings(settings)
    plan = plan or store.chapter_plan(chapter)
    word_target = int(word_target or plan.get("word_target") or settings.get("word_target") or 1500)
    style_profile = store.style_profile()
    projection = bible.project_state(store.root, chapter - 1)

    degraded: List[str] = []
    if retrieval is None:
        retrieval = []
        degraded.append("retrieval_unavailable：本章未进行检索，不注入召回片段")
    elif not retrieval:
        degraded.append("retrieval_no_hits：检索无命中（首章或相关度不足）")

    sections = [
        ContextSection("style", "P0", _style_text(style_profile), pinned=True),
        ContextSection(
            "task",
            "P0",
            _task_text(plan, chapter, guidance=guidance, beats=beats, word_target=word_target),
            pinned=True,
        ),
        ContextSection("hard_facts", "P1", _hard_facts_text(plan, projection, chapter), pinned=True),
        ContextSection("near", "P2", _near_text(store, chapter), pinned=False),
        ContextSection("mid", "P3", _mid_text(store, chapter), pinned=False),
        ContextSection("far", "P3", _far_text(store, chapter), pinned=False),
        ContextSection("retrieved", "P4", _retrieved_text(retrieval), pinned=False),
    ]
    for section in sections:
        section.tokens = estimate_tokens(section.text)

    pack = ContextPack(chapter=chapter, sections=sections, budget=budget.to_dict(), degraded=degraded)
    total = pack.total_tokens

    # 第一轮：只对非关键分区做配额截断
    if total > budget.target:
        for section in sections:
            if section.pinned:
                continue
            allocation = budget.allocation(section.name)
            if section.tokens > allocation:
                _trim_section(section, allocation)
        total = pack.total_tokens

    # 第二轮：按 retrieved → far → mid → near 逐步减半，最后丢弃
    for name in TRIM_ORDER:
        if pack.total_tokens <= budget.target:
            break
        section = pack.section(name)
        if section is None or not section.text:
            continue
        allocation = budget.allocation(name)
        for ratio in (0.5, 0.25):
            if section.tokens <= max(32, int(allocation * ratio)):
                break
            _trim_section(section, max(32, int(allocation * ratio)))
            if pack.total_tokens <= budget.target:
                break
        if pack.total_tokens > budget.target and section.text:
            pack.dropped.append(
                {"name": name, "reason": "budget", "priority": section.priority, "tokens": section.tokens}
            )
            section.text = ""
            section.tokens = 0
            section.trimmed = True

    # 第三轮：仍超预算则标记降级，但不裁 P0/P1
    if pack.total_tokens > budget.target:
        pack.over_budget = True
        degraded.append(
            f"over_budget：P0/P1 固定 {pack.total_tokens} tokens 超过 target {budget.target}，"
            "建议调大 context_window 或改用分段写作"
        )

    pack.sources = [
        {"type": "summary", "ref": f"{ch:04d}"} for ch in range(max(1, chapter - 3), chapter)
        if summaries.read_l0(store, ch)
    ]
    pack.sources.extend({"type": "retrieval", "ref": str(i.get("chapter") or i.get("source") or "")}
                        for i in (retrieval or []))
    return pack
