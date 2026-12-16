# ainovel/quality/rules.py
# -*- coding: utf-8 -*-
"""规则级一致性检查（零成本，不调用模型）。

五条规则：
1. 死者出场（rule.dead_character）
2. 已毁/已失道具被使用（rule.item_unavailable）
3. 地点瞬移（rule.location_teleport）
4. 时间倒退（rule.time_regression）
5. 伏笔逾期（rule.foreshadow_overdue）
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from ..domain import Issue
from .style import split_paragraphs, split_sentences

_ACTION_VERBS = (
    "说", "道", "问", "答", "喊", "笑", "走", "跑", "站", "坐", "推门", "开门",
    "伸手", "抬手", "抬头", "点头", "摇头", "握", "拔", "挥", "掏出", "拿起",
    "转身", "看", "盯", "递", "接过", "迈步", "进门",
)
_FLASHBACK_MARKERS = ("回忆", "梦", "坟", "尸体", "遗像", "想起", "生前", "照片", "遗物", "旧信")
_UNAVAILABLE_STATES = (
    "destroyed", "lost", "broken", "missing",
    "已毁", "断裂", "破碎", "丢失", "遗失", "被夺", "耗尽", "焚毁",
)
_USE_VERBS = ("握", "拔", "挥", "掏出", "拿出", "递给", "使用", "按在", "抵住", "举起", "抽出", "佩戴")
_TRAVEL_MARKERS = (
    "赶到", "赶到", "前往", "路上", "途中", "抵达", "回到", "离开", "走出", "走进",
    "跨过", "赶回", "出门", "上马", "马车", "船", "翻过", "穿过", "顺着", "一路",
)
_TIME_SLOTS = {
    "凌晨": 1, "清晨": 2, "早上": 3, "早晨": 3, "上午": 4, "正午": 5, "中午": 5,
    "午后": 6, "下午": 6, "傍晚": 7, "黄昏": 7, "入夜": 8, "夜": 8, "深夜": 9, "半夜": 9,
}


def parse_story_time(value: Any) -> Optional[int]:
    """把「第三日 黄昏」这类时间锚转成可比较的整数（天×10+时段）。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value)
    day = 0
    matched = False
    m = re.search(r"第\s*([零一二三四五六七八九十百\d]+)\s*[日天]", text)
    if m:
        day = _cn_number(m.group(1))
        matched = True
    slot = 0
    for key, value_slot in _TIME_SLOTS.items():
        if key in text:
            slot = value_slot
            matched = True
            break
    if not matched:
        return None
    return day * 10 + slot


def _cn_number(text: str) -> int:
    if text.isdigit():
        return int(text)
    numerals = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
                "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
    if text == "十":
        return 10
    if "十" in text:
        left, _, right = text.partition("十")
        tens = numerals.get(left, 1) if left else 1
        ones = numerals.get(right, 0) if right else 0
        return tens * 10 + ones
    return numerals.get(text, 0)


def _find_sentence(text: str, position: int) -> Tuple[int, int, str]:
    for start, end, sentence in split_sentences(text):
        if start <= position <= end:
            return start, end, sentence
    return position, position, ""


def _paragraph_of(text: str, position: int) -> Tuple[int, int]:
    for idx, (start, end, _para) in enumerate(split_paragraphs(text)):
        if start <= position < end:
            return idx, start
    return 0, 0


def _issue(code: str, message: str, *, text: str, position: int, evidence: str,
           severity: str = "blocker", suggestion: str = "", chapter: int = 0) -> Issue:
    paragraph, _start = _paragraph_of(text, position)
    start, end, sentence = _find_sentence(text, position)
    return Issue(
        code=code,
        kind="rule",
        severity=severity,
        message=message,
        paragraph=paragraph,
        span=[start, end],
        evidence=(evidence or sentence)[:160],
        suggestion=suggestion,
        source="consistency_rules",
        chapter=chapter,
    )


def _names_of(char: Dict[str, Any]) -> List[str]:
    names = [char.get("name") or ""] + list(char.get("aliases") or [])
    return [name for name in names if name]


def check_dead_characters(
    text: str,
    projection: Dict[str, Any],
    *,
    plan: Optional[Dict[str, Any]] = None,
    chapter: int = 0,
) -> List[Issue]:
    issues: List[Issue] = []
    cast_names = set(str(c) for c in ((plan or {}).get("characters_involved") or []))
    for char in (projection.get("characters") or {}).values():
        if char.get("status") != "dead":
            continue
        for name in _names_of(char):
            matches = list(re.finditer(re.escape(name), text))
            if not matches:
                continue
            hit = None
            for match in matches:
                _start, _end, sentence = _find_sentence(text, match.start())
                if any(marker in sentence for marker in _FLASHBACK_MARKERS):
                    continue
                if any(verb in sentence for verb in _ACTION_VERBS) or name in cast_names:
                    hit = match
                    break
            if hit is None:
                continue
            issues.append(
                _issue(
                    "rule.dead_character",
                    f"已死亡角色「{name}」在本章出场并有行动/台词",
                    text=text,
                    position=hit.start(),
                    evidence=_find_sentence(text, hit.start())[2],
                    suggestion="改成回忆/尸体/遗物提及，或从章表中移除此人",
                    chapter=chapter,
                )
            )
            break
    return issues


def check_items(
    text: str,
    projection: Dict[str, Any],
    *,
    chapter: int = 0,
) -> List[Issue]:
    issues: List[Issue] = []
    for char in (projection.get("characters") or {}).values():
        for item in char.get("inventory") or []:
            name = item.get("item") or ""
            state = str(item.get("state") or "")
            description = str(item.get("description") or "")
            unavailable = state in _UNAVAILABLE_STATES or any(
                word in state + description for word in ("已毁", "断裂", "丢失", "遗失", "被夺", "焚毁")
            )
            if not name or not unavailable:
                continue
            for match in re.finditer(re.escape(name), text):
                _start, _end, sentence = _find_sentence(text, match.start())
                if any(verb in sentence for verb in _USE_VERBS):
                    issues.append(
                        _issue(
                            "rule.item_unavailable",
                            f"道具「{name}」状态为「{state or '不可用'}」，本章仍被使用",
                            text=text,
                            position=match.start(),
                            evidence=sentence,
                            suggestion="补一句修复/取回的过程，或换成仍在身上的道具",
                            chapter=chapter,
                        )
                    )
                    break
    return issues


def check_location_teleport(
    text: str,
    plan: Dict[str, Any],
    prev_plan: Optional[Dict[str, Any]],
    *,
    chapter: int = 0,
) -> List[Issue]:
    if not prev_plan:
        return []
    current = str(plan.get("location") or "").strip()
    previous = str(prev_plan.get("location") or "").strip()
    if not current or not previous or current == previous:
        return []
    if any(marker in text for marker in _TRAVEL_MARKERS):
        return []
    return [
        _issue(
            "rule.location_teleport",
            f"地点从「{previous}」直接跳到「{current}」，正文没有任何移动交代",
            text=text,
            position=0,
            evidence=f"上一章地点：{previous}；本章地点：{current}",
            severity="major",
            suggestion="补一句路程/时间过渡，或把本章地点改回上一章",
            chapter=chapter,
        )
    ]


def check_time_regression(
    plan: Dict[str, Any],
    prev_plan: Optional[Dict[str, Any]],
    text: str,
    *,
    chapter: int = 0,
) -> List[Issue]:
    if not prev_plan:
        return []
    current = parse_story_time(plan.get("story_time"))
    previous = parse_story_time(prev_plan.get("story_time"))
    if current is None or previous is None or current >= previous:
        return []
    return [
        _issue(
            "rule.time_regression",
            f"故事时间倒退：上一章「{prev_plan.get('story_time')}」→ 本章「{plan.get('story_time')}」",
            text=text,
            position=0,
            evidence=f"{previous} > {current}",
            severity="major",
            suggestion="调整本章时间锚，或把本章标为倒叙并写明",
            chapter=chapter,
        )
    ]


def check_foreshadows(
    projection: Dict[str, Any],
    chapter: int,
    text: str,
) -> List[Issue]:
    issues: List[Issue] = []
    for thread in (projection.get("threads") or {}).values():
        if thread.get("status") not in ("open", "advanced"):
            continue
        due = thread.get("due") or [None, None]
        due_by = due[1] if isinstance(due, list) and len(due) > 1 else None
        if not due_by:
            continue
        try:
            due_by = int(due_by)
        except (TypeError, ValueError):
            continue
        if chapter <= due_by:
            continue
        issues.append(
            Issue(
                code="rule.foreshadow_overdue",
                kind="rule",
                severity="major",
                message=f"伏笔「{thread.get('title') or thread.get('id')}」应于第 {due_by} 章前回收，现已逾期",
                paragraph=None,
                span=None,
                evidence=str(thread.get("detail") or "")[:160],
                suggestion="本章回收该伏笔，或在账本里延长 due",
                source="consistency_rules",
                chapter=chapter,
            )
        )
    return issues


_ADDRESS_RE = re.compile(r"([\u4e00-\u9fa5]{1,2})(师傅|先生|女士|老板)")
_ADDRESS_GENERIC = {"老师", "老", "小", "大", "工", "厨", "店", "东", "板"}


def check_unknown_address(
    text: str,
    projection: Dict[str, Any],
    *,
    chapter: int = 0,
) -> List[Issue]:
    """v0.7.5：正文出现「X师傅/X先生/X女士/X老板」而 X 不在人物表姓氏里 → major。

    正常称谓（如人物表里有陈鹤时写「陈师傅」）不误报；「老师傅」这类泛称跳过。
    """
    casts: List[str] = []
    for char in (projection.get("characters") or {}).values():
        name = str(char.get("name") or "").strip()
        if name:
            casts.append(name)
        casts.extend(str(alias).strip() for alias in (char.get("aliases") or []) if str(alias).strip())
    if not casts:
        return []
    surnames = {name[0] for name in casts if name}
    issues: List[Issue] = []
    seen: set = set()
    for match in _ADDRESS_RE.finditer(text or ""):
        who = match.group(1)
        core = who.lstrip("老小大") or who
        if who in _ADDRESS_GENERIC or core in _ADDRESS_GENERIC:
            continue
        known = any(name.startswith(core) or core.startswith(name) for name in casts)
        if not known and core and core[0] in surnames and len(core) <= 2:
            known = True
        if known or (match.start(), who) in seen:
            continue
        seen.add((match.start(), who))
        found = [name for name in casts if name.startswith(core) or core.startswith(name)]
        message = (f"出现未给出的称谓「{who}」：人物表里没有姓「{core[0]}」的人"
                   if not found else f"称谓「{who}」与人物的姓名/身份不一致")
        issues.append(
            _issue(
                "rule.unknown_address_term",
                message,
                text=text,
                position=match.start(),
                evidence=match.group(0),
                severity="major",
                suggestion="改用人物表里的姓名与身份称谓，不要新造称呼",
                chapter=chapter,
            )
        )
    return issues


def check_rules(
    *,
    text: str,
    chapter: int,
    plan: Dict[str, Any],
    projection: Dict[str, Any],
    prev_plan: Optional[Dict[str, Any]] = None,
) -> List[Issue]:
    issues: List[Issue] = []
    issues.extend(check_dead_characters(text, projection, plan=plan, chapter=chapter))
    issues.extend(check_items(text, projection, chapter=chapter))
    issues.extend(check_location_teleport(text, plan, prev_plan, chapter=chapter))
    issues.extend(check_time_regression(plan, prev_plan, text, chapter=chapter))
    issues.extend(check_foreshadows(projection, chapter, text))
    issues.extend(check_unknown_address(text, projection, chapter=chapter))
    return issues
