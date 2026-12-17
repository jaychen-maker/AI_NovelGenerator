# ainovel/engine/extract.py
# -*- coding: utf-8 -*-
"""commit 时的增量抽取（v0.7.1）：LLM 抽取 + schema 校验 + 重试 + 本地修复 + 确定性回退。

安全底线：任何一步失败都不写坏账本。
- LLM 输出先过本模块的 schema 校验（比 story_bible.validate_delta 更严：
  人物 id 必须存在、状态字段必须在白名单、伏笔 id 必须存在、L0 摘要必须非空）；
- 校验失败重试一次（把错误原因反馈给模型）；
- 仍失败先做一次本地修复（提取 JSON、补结构性必填字段、丢弃非法条目），
  修复后仍不合规才回退到「由章表确定性生成」的最小增量，并标记 source=fallback；
- 回退增量按章表把 plant/advance/payoff 落账，participants 取本章 cast，
  同时置 patch_incomplete=true，绝不静默写空 delta；
- 回退增量仍要过 story_bible.validate_delta，仍失败就整章不写增量。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..errors import LLMError, PolicyBlockedError
from ..prompts import templates
from ..store import bible
from ..util import first_json_object

# 允许由本章增量直接改写的角色字段（白名单，避免模型写坏任意键）
ALLOWED_STATE_FIELDS = {
    "status",
    "location",
    "body_state",
    "physical_notes",
    "psychology",
    "emotional_state",
    "description",
    "arc_stage",
    "last_seen_chapter",
    "role",
    "aliases",
}

CallFn = Callable[..., Any]


@dataclass
class ExtractOutcome:
    delta: Optional[Dict[str, Any]] = None
    l0: Optional[Dict[str, Any]] = None
    source: str = "llm"  # llm | fallback | none
    attempts: int = 0
    degraded: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    patch_incomplete: bool = False


def _character_ids(projection: Dict[str, Any]) -> Dict[str, str]:
    """id / 姓名 / 别名 → 角色 id。"""
    index: Dict[str, str] = {}
    for char_id, char in (projection.get("characters") or {}).items():
        index[str(char_id)] = str(char_id)
        if char.get("name"):
            index[str(char["name"])] = str(char_id)
        for alias in char.get("aliases") or []:
            index[str(alias)] = str(char_id)
    return index


def validate_extraction(data: Dict[str, Any], *, chapter: int,
                        projection: Dict[str, Any]) -> List[str]:
    """手写轻量 schema 校验；返回错误列表（空表示通过）。"""
    problems: List[str] = []
    if not isinstance(data, dict):
        return ["顶层不是 JSON 对象"]
    if data.get("chapter") != chapter:
        problems.append(f"chapter 应为 {chapter}，实际 {data.get('chapter')!r}")

    chars = _character_ids(projection)
    new_ids = set()
    if "new_entities" in data:
        if not isinstance(data.get("new_entities"), list):
            problems.append("new_entities 不是数组")
        else:
            for idx, entity in enumerate(data["new_entities"]):
                if not isinstance(entity, dict) or not str(entity.get("name") or "").strip():
                    problems.append(f"new_entities[{idx}] 缺少 name")
                    continue
                if entity.get("id"):
                    new_ids.add(str(entity["id"]))

    if not isinstance(data.get("events"), list):
        problems.append("events 不是数组")
    else:
        for idx, event in enumerate(data["events"]):
            if not isinstance(event, dict) or not str(event.get("summary") or "").strip():
                problems.append(f"events[{idx}] 缺少 summary")
            elif event.get("participants") is not None and not isinstance(event["participants"], list):
                problems.append(f"events[{idx}].participants 不是数组")

    if not isinstance(data.get("state_changes"), list):
        problems.append("state_changes 不是数组")
    else:
        for idx, change in enumerate(data["state_changes"]):
            where = f"state_changes[{idx}]"
            if not isinstance(change, dict):
                problems.append(f"{where} 不是对象")
                continue
            char = str(change.get("char") or "")
            if not char:
                problems.append(f"{where} 缺少 char")
            elif char not in chars and char not in new_ids:
                problems.append(f"{where}.char 未在人物表中：{char}")
            field_name = str(change.get("field") or "")
            if field_name not in ALLOWED_STATE_FIELDS:
                problems.append(f"{where}.field 不在白名单：{field_name or '空'}")
            if "to" not in change:
                problems.append(f"{where} 缺少 to")
            if not str(change.get("evidence") or "").strip():
                problems.append(f"{where} 缺少 evidence")

    if "relation_changes" in data:
        if not isinstance(data["relation_changes"], list):
            problems.append("relation_changes 不是数组")
        else:
            for idx, change in enumerate(data["relation_changes"]):
                if not isinstance(change, dict):
                    problems.append(f"relation_changes[{idx}] 不是对象")
                    continue
                for key in ("from", "to"):
                    value = str(change.get(key) or "")
                    if value and value not in chars and value not in new_ids:
                        problems.append(f"relation_changes[{idx}].{key} 未在人物表中：{value}")
                if not change.get("from") or not change.get("to"):
                    problems.append(f"relation_changes[{idx}] 缺少 from/to")

    thread_ids = set((projection.get("threads") or {}).keys())
    threads = data.get("threads")
    if threads is not None:
        if not isinstance(threads, dict):
            problems.append("threads 不是对象")
        else:
            for key in ("opened", "advanced", "closed"):
                if key in threads and not isinstance(threads[key], list):
                    problems.append(f"threads.{key} 不是数组")
            opened_ids = set()
            for idx, item in enumerate(threads.get("opened") or []):
                if isinstance(item, str) and item:
                    opened_ids.add(item)
                elif isinstance(item, dict) and item.get("id"):
                    opened_ids.add(str(item["id"]))
                    if not str(item.get("title") or "").strip():
                        problems.append(f"threads.opened[{idx}] 缺少 title")
                else:
                    problems.append(f"threads.opened[{idx}] 缺少 id")
            for key in ("advanced", "closed"):
                for idx, item in enumerate(threads.get(key) or []):
                    thread_id = item.get("id") if isinstance(item, dict) else item
                    thread_id = str(thread_id or "")
                    if not thread_id:
                        problems.append(f"threads.{key}[{idx}] 缺少 id")
                    elif thread_id not in thread_ids and thread_id not in opened_ids:
                        problems.append(f"threads.{key}[{idx}] 未在伏笔表中：{thread_id}")
                    elif isinstance(item, dict) and not str(item.get("evidence") or "").strip():
                        problems.append(f"threads.{key}[{idx}] 缺少 evidence")

    if "world_claims" in data and not isinstance(data["world_claims"], list):
        problems.append("world_claims 不是数组")

    l0 = data.get("l0")
    if not isinstance(l0, dict) or not str(l0.get("summary") or "").strip():
        problems.append("l0.summary 缺失")
    elif not isinstance(l0.get("events", []), list):
        problems.append("l0.events 不是数组")
    return problems


def repair_extraction(data: Any, *, chapter: int,
                      projection: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """对 schema 不合规的抽取结果做一次本地修复。

    只补结构性字段（章节号、数组类型、evidence 占位）与丢弃非法条目；
    l0.summary 这类需要内容判断的字段不编造，缺失即视为无法修复（交给确定性回退）。
    """
    if not isinstance(data, dict):
        return None, ["顶层不是 JSON 对象"]
    notes: List[str] = []
    fixed = dict(data)
    if fixed.get("chapter") != chapter:
        fixed["chapter"] = chapter
        notes.append("chapter_fixed")

    for key in ("events", "state_changes", "relation_changes", "new_entities", "world_claims"):
        if key in fixed and not isinstance(fixed.get(key), list):
            fixed[key] = []
            notes.append(f"{key}_coerced")

    chars = _character_ids(projection)
    new_ids = {str(item.get("id")) for item in (fixed.get("new_entities") or [])
               if isinstance(item, dict) and item.get("id")}

    events: List[Dict[str, Any]] = []
    for event in fixed.get("events") or []:
        if not isinstance(event, dict) or not str(event.get("summary") or "").strip():
            notes.append("event_dropped")
            continue
        participants = event.get("participants")
        if participants is not None and not isinstance(participants, list):
            participants = []
            notes.append("participants_coerced")
        events.append({**event, "summary": str(event["summary"]).strip(),
                       **({"participants": participants} if participants is not None else {})})
    fixed["events"] = events

    changes: List[Dict[str, Any]] = []
    for change in fixed.get("state_changes") or []:
        if not isinstance(change, dict):
            notes.append("state_change_dropped")
            continue
        char = str(change.get("char") or "")
        field_name = str(change.get("field") or "")
        if (char not in chars and char not in new_ids) or field_name not in ALLOWED_STATE_FIELDS \
                or "to" not in change:
            notes.append("state_change_dropped")
            continue
        if not str(change.get("evidence") or "").strip():
            change = {**change, "evidence": "（模型未给出证据，按正文回填）"}
            notes.append("evidence_filled")
        changes.append(change)
    fixed["state_changes"] = changes

    if "relation_changes" in fixed:
        fixed["relation_changes"] = [
            item for item in fixed.get("relation_changes") or []
            if isinstance(item, dict) and item.get("from") and item.get("to")
        ]

    fixed["new_entities"] = [
        item for item in fixed.get("new_entities") or []
        if isinstance(item, dict) and str(item.get("name") or "").strip()
    ]

    threads = fixed.get("threads")
    if threads is not None and not isinstance(threads, dict):
        threads = {}
        notes.append("threads_coerced")
    threads = threads or {}
    thread_ids = set((projection.get("threads") or {}).keys())
    opened: List[Dict[str, Any]] = []
    for item in threads.get("opened") or []:
        if isinstance(item, str) and item:
            opened.append({"id": item, "title": item})
        elif isinstance(item, dict) and item.get("id"):
            opened.append({"title": str(item.get("title") or item["id"]), **item})
        else:
            notes.append("thread_opened_dropped")
    opened_ids = {str(item.get("id")) for item in opened}
    normalized_threads: Dict[str, Any] = {"opened": opened, "advanced": [], "closed": []}
    for key in ("advanced", "closed"):
        rows: List[Dict[str, Any]] = []
        for item in threads.get(key) or []:
            thread_id = str((item.get("id") if isinstance(item, dict) else item) or "")
            if not thread_id or (thread_id not in thread_ids and thread_id not in opened_ids):
                notes.append(f"thread_{key}_dropped")
                continue
            row = dict(item) if isinstance(item, dict) else {"id": thread_id}
            if not str(row.get("evidence") or "").strip():
                row["evidence"] = "（模型未给出证据，按章表回填）"
                notes.append("thread_evidence_filled")
            rows.append(row)
        normalized_threads[key] = rows
    fixed["threads"] = normalized_threads

    l0 = fixed.get("l0")
    if not isinstance(l0, dict) or not str(l0.get("summary") or "").strip():
        return None, notes + ["l0_summary_missing"]
    if not isinstance(l0.get("events", []), list):
        l0 = {**l0, "events": []}
        notes.append("l0_events_coerced")
    fixed["l0"] = l0
    return fixed, notes


_EMOTION_WORDS = (
    "紧张", "慌乱", "愤怒", "害怕", "恐惧", "开心", "高兴", "焦急", "不安", "激动",
    "悲伤", "兴奋", "惊讶", "羞愧", "得意", "失落", "绝望", "委屈", "烦躁", "焦虑",
)


def _split_body_state(value: Any) -> Tuple[str, str, List[str]]:
    """v0.7.5：body_state 只留身体状态；情绪词拆出来移到 emotional_state。"""
    text = str(value or "").strip()
    if not text:
        return "", "", []
    body: List[str] = []
    emotion: List[str] = []
    hits: List[str] = []
    for clause in re.split(r"[，,、；;。]", text):
        clause = clause.strip()
        if not clause:
            continue
        found = [word for word in _EMOTION_WORDS if word in clause]
        if found:
            emotion.append(clause)
            hits.extend(word for word in found if word not in hits)
        else:
            body.append(clause)
    return "，".join(body), "，".join(emotion), hits


# v0.7.9：body_state 只接受身体状态的白名单词或「部位 + 症状」形态
_BODY_STATE_WORDS = (
    "健康", "受伤", "重伤", "轻伤", "擦伤", "淤青", "疲惫", "昏迷", "中毒",
    "失血", "骨折", "发烧", "发热", "饥饿", "醉酒", "虚弱", "死亡", "失踪",
    "瘫痪", "窒息", "痊愈", "康复",
)
_BODY_INJURY_WORDS = ("旧伤", "伤口", "刀伤", "枪伤", "绷带", "包扎", "疤痕")
_BODY_PART_RE = re.compile(
    r"(左|右)?(臂|胳膊|手臂|腿|脚|手指|手腕|肩|背|腰|头|额头|胸口|腹部|肋骨|膝|踝|腕|颈|喉咙|眼睛)")
_BODY_SYMPTOM_RE = re.compile(r"(伤|血|痛|疼|麻|肿|烧|缠|包|缝|断|裂)")


def _is_body_clause(clause: str) -> bool:
    """v0.7.9：单句是否属于身体状态（白名单词或部位+症状形态）。"""
    if any(word in clause for word in _BODY_STATE_WORDS):
        return True
    if any(word in clause for word in _BODY_INJURY_WORDS):
        return True
    return bool(_BODY_PART_RE.search(clause) and _BODY_SYMPTOM_RE.search(clause))


def _participants_from_text(blob: str, chars: Dict[str, str]) -> List[str]:
    """v0.7.7：扫摘要/正文里出现的姓名与别名，返回对应人物 id（最多 4 个）。"""
    if not blob:
        return []
    found: List[str] = []
    for key, char_id in chars.items():
        name = str(key)
        if not re.fullmatch(r"[\u4e00-\u9fa5]{2,4}", name):
            continue
        if name in blob and char_id not in found:
            found.append(char_id)
        if len(found) >= 4:
            break
    return found


def _participants_fallback(plan_row: Optional[Dict[str, Any]], chars: Dict[str, str],
                           summary: str, text: str) -> List[str]:
    """participants 为空时回退：本章 cast → 事件摘要/正文里出现的人名。"""
    resolved: List[str] = []
    cast = (plan_row or {}).get("characters_involved") or (plan_row or {}).get("cast") or []
    for item in cast:
        char_id = chars.get(str(item))
        if char_id and char_id not in resolved:
            resolved.append(char_id)
    if resolved:
        return resolved
    blob = f"{summary} {text or ''}"
    names = {name: char_id for name, char_id in chars.items()
             if re.fullmatch(r"[\u4e00-\u9fa5]{2,4}", str(name))}
    for name in sorted(names, key=len, reverse=True):
        if name in blob and names[name] not in resolved:
            resolved.append(names[name])
    return resolved


def normalize_delta(data: Dict[str, Any], chapter: int, *, source: str = "llm",
                    projection: Optional[Dict[str, Any]] = None,
                    plan_row: Optional[Dict[str, Any]] = None,
                    text: str = "",
                    notes: Optional[List[str]] = None) -> Dict[str, Any]:
    notes = notes if notes is not None else []
    payload = {key: data.get(key) for key in (
        "events", "state_changes", "relation_changes", "new_entities", "threads", "world_claims",
    ) if key in data}
    payload["chapter"] = chapter
    payload.setdefault("events", [])
    payload.setdefault("state_changes", [])
    payload.setdefault("relation_changes", [])
    payload.setdefault("new_entities", [])
    payload.setdefault("threads", {"opened": [], "advanced": [], "closed": []})
    payload.setdefault("world_claims", [])
    # v0.7.2：participants 里的「未知」解析为 cast，解析不到就丢弃
    chars = _character_ids(projection or {})
    for event in payload["events"]:
        if not isinstance(event, dict):
            continue
        cleaned: List[str] = []
        if isinstance(event.get("participants"), list):
            for item in event["participants"]:
                key = str(item or "").strip()
                if not key or key.lower() in ("未知", "unknown", "?", "none", "null"):
                    continue
                resolved = chars.get(key)
                if resolved is None and projection:
                    continue
                if resolved and resolved not in cleaned:
                    cleaned.append(resolved)
        if not cleaned:
            # v0.7.5：cast 非空时不得写 []，回退到本章 cast 或摘要里的人名
            fallback = _participants_fallback(plan_row, chars, str(event.get("summary") or ""), text)
            if fallback:
                cleaned = fallback
                notes.append("participants_fallback")
        # v0.7.7：按 characters 的 name/aliases 扫摘要与本章正文，配角也入账
        matched = _participants_from_text(
            f"{event.get('summary') or ''} {text or ''}", chars)
        added = [item for item in matched if item not in cleaned]
        if added:
            cleaned.extend(added)
            notes.append("participants_name_match")
        event["participants"] = cleaned

    # v0.7.9：LLM 没给 events 时也要落一条事件，participants 至少含本章 cast
    if not payload["events"]:
        l0 = data.get("l0") if isinstance(data.get("l0"), dict) else {}
        summary = (str(l0.get("summary") or "").strip()
                   or str((plan_row or {}).get("goal") or (plan_row or {}).get("title") or "").strip()
                   or f"第{chapter}章")
        participants = _participants_fallback(plan_row, chars, summary, text)
        matched = [item for item in _participants_from_text(f"{summary} {text or ''}", chars)
                   if item not in participants]
        participants.extend(matched)
        payload["events"] = [{
            "summary": summary,
            "participants": participants,
            "location": str((plan_row or {}).get("location") or ""),
            "fallback": True,
        }]
        notes.append("events_fallback")
        if participants:
            notes.append("participants_fallback")
        if matched:
            notes.append("participants_name_match")

    # v0.7.5：body_state 只许身体状态，情绪词移到 emotional_state 或丢弃
    # v0.7.9：不匹配白名单/形态的 body_state 置「未知」，原文进 physical_notes
    changes: List[Dict[str, Any]] = []
    for change in payload["state_changes"]:
        if not isinstance(change, dict):
            continue
        if str(change.get("field") or "") != "body_state":
            changes.append(change)
            continue
        raw = str(change.get("to") or "").strip()
        if not raw:
            continue
        body, emotion, hits = _split_body_state(raw)
        clauses = [item for item in body.split("，") if item.strip()]
        valid = [item for item in clauses if _is_body_clause(item)]
        invalid = [item for item in clauses if not _is_body_clause(item)]
        if hits or invalid:
            detail = "、".join(hits) if hits else "、".join(invalid)
            notes.append(f"body_state_invalid:{detail}" if detail else "body_state_invalid")
        if valid:
            changes.append({**change, "to": "，".join(valid)})
        else:
            changes.append({**change, "to": "未知"})
        if invalid or not valid:
            changes.append({**change, "field": "physical_notes", "to": raw})
        if emotion:
            changes.append({**change, "field": "emotional_state", "to": emotion})
    payload["state_changes"] = changes
    payload["source"] = source
    return payload


def fallback_l0(chapter: int, plan_row: Dict[str, Any], *, reason: str = "") -> Dict[str, Any]:
    return {
        "summary": f"{plan_row.get('goal') or plan_row.get('title') or ''}".strip() or f"第{chapter}章",
        "events": [{"summary": plan_row.get("goal") or "", "chapter": chapter}],
        "open_threads": [],
        "style_notes": reason or "抽取失败，摘要由章表回填",
        "source": "fallback",
    }


def deterministic_delta(chapter: int, plan_row: Dict[str, Any],
                        projection: Dict[str, Any], *, reason: str = "") -> Dict[str, Any]:
    """由章表与投影生成最小但合法的增量（绝不编造正文里没有的新事实）。

    v0.7.1：participants 取本章 cast；伏笔按章表 foreshadow_ops 的
    plant / advance / payoff 落账，抽取失败也不会留下空人物与全 open 的伏笔。
    """
    chars = _character_ids(projection)
    cast = plan_row.get("characters_involved") or plan_row.get("cast") or []
    participants: List[str] = []
    for item in cast:
        key = str(item)
        resolved = chars.get(key)
        if resolved and resolved not in participants:
            participants.append(resolved)
    if not participants:
        # cast 非空时不得写 []：解析不到 id 就保留原始姓名
        participants = [str(item) for item in cast if str(item).strip()][:4]

    state_changes = [
        {
            "char": char_id,
            "field": "last_seen_chapter",
            "to": chapter,
            "cause": "本章出场（确定性回填）",
            "evidence": f"第{chapter}章正文与章表",
        }
        for char_id in participants
    ]

    thread_ids = set((projection.get("threads") or {}).keys())
    opened: List[Dict[str, Any]] = []
    advanced: List[Dict[str, Any]] = []
    closed: List[Dict[str, Any]] = []
    ops = [op for op in (plan_row.get("foreshadow_ops") or []) if isinstance(op, dict)]
    if not ops and str(plan_row.get("hook") or "").strip():
        # 章表没给伏笔安排时，用本章 hook 落一条可追踪的伏笔，避免全空
        ops = [{"id": f"T-{chapter:03d}", "op": "plant", "title": str(plan_row["hook"])[:24]}]
    for index, op in enumerate(ops):
        thread_id = str(op.get("id") or f"T-{chapter:03d}-{index + 1}")
        action = str(op.get("op") or "plant")
        title = str(op.get("title") or op.get("detail") or plan_row.get("hook")
                    or plan_row.get("title") or f"第{chapter}章线索")[:40]
        if action == "plant":
            if thread_id in thread_ids or any(item["id"] == thread_id for item in opened):
                advanced.append({"id": thread_id, "evidence": f"第{chapter}章延续"})
            else:
                opened.append({"id": thread_id, "title": title, "kind": "foreshadow",
                               "detail": str(op.get("detail") or ""),
                               "due": [chapter + 2, chapter + 4]})
        elif action == "advance":
            if thread_id in thread_ids:
                advanced.append({"id": thread_id, "evidence": f"第{chapter}章推进"})
            else:
                opened.append({"id": thread_id, "title": title, "kind": "foreshadow",
                               "detail": "", "due": [chapter + 2, chapter + 4]})
        elif action in ("payoff", "close", "closed"):
            if thread_id in thread_ids:
                closed.append({"id": thread_id, "evidence": f"第{chapter}章回收",
                               "payoff_chapter": chapter})
            else:
                opened.append({"id": thread_id, "title": title, "kind": "foreshadow",
                               "detail": "", "due": [None, None]})

    goal = plan_row.get("goal") or plan_row.get("title") or "推进主线"
    turn = plan_row.get("turn") or ""
    return {
        "chapter": chapter,
        "events": [{
            "summary": (f"{goal}" + (f"；转折：{turn}" if turn else "")).strip(),
            "participants": participants,
            "location": plan_row.get("location") or "",
        }],
        "state_changes": state_changes,
        "relation_changes": [],
        "new_entities": [],
        "threads": {"opened": opened, "advanced": advanced, "closed": closed},
        "world_claims": [],
        "source": "fallback",
        "fallback_reason": reason,
    }


class DeltaExtractor:
    """在 commit 阶段调用；失败绝不抛给主流程（PolicyBlocked 除外）。"""

    def __init__(self, call: CallFn, *, retries: int = 1) -> None:
        self.call = call
        self.retries = max(0, int(retries))

    def run(self, chapter: int, text: str, plan_row: Dict[str, Any],
            projection: Dict[str, Any]) -> ExtractOutcome:
        outcome = ExtractOutcome()
        characters = list((projection.get("characters") or {}).values())
        threads = [t for t in (projection.get("threads") or {}).values()
                   if t.get("status") in ("open", "advanced")]
        meta = {
            "chapter": chapter,
            "chapter_plan": plan_row,
            "characters": characters,
            "threads": threads,
        }

        last_data: Optional[Dict[str, Any]] = None
        for attempt in range(1, self.retries + 2):
            outcome.attempts = attempt
            user = templates.extract_prompt(chapter, text, characters, threads)
            if attempt > 1 and outcome.errors:
                user += "\n\n" + templates.extract_retry_prompt(outcome.errors[-1])
            try:
                response = self.call(
                    "extractor", "extract", templates.SYSTEM_EXTRACTOR, user,
                    chapter=chapter, expect_json=True, meta=meta,
                )
            except PolicyBlockedError:
                raise
            except LLMError as error:
                outcome.errors.append(f"llm:{error.kind}")
                outcome.degraded.append(f"extract_failed:{error.kind}")
                continue

            data = first_json_object(getattr(response, "text", "") or "")
            if data is None:
                outcome.errors.append("invalid_json")
                outcome.degraded.append("extract_invalid_json")
                continue
            last_data = data
            problems = validate_extraction(data, chapter=chapter, projection=projection)
            if problems:
                outcome.errors.append("schema:" + "；".join(problems[:6]))
                outcome.degraded.append("extract_schema_invalid")
                continue

            delta = normalize_delta(data, chapter, projection=projection, plan_row=plan_row,
                                    text=text, notes=outcome.degraded)
            ledger_errors = [i for i in bible.validate_delta(delta) if i.get("level") == "ERROR"]
            if ledger_errors:
                outcome.errors.append("ledger:" + str(ledger_errors[:3]))
                outcome.degraded.append("extract_ledger_invalid")
                continue
            outcome.delta = delta
            outcome.l0 = data.get("l0")
            outcome.source = "llm"
            return outcome

        # v0.7.1：重试仍不合规时，先做一次本地修复（补结构性字段、丢弃非法条目）
        if last_data is not None:
            repaired, notes = repair_extraction(last_data, chapter=chapter, projection=projection)
            if repaired is not None:
                problems = validate_extraction(repaired, chapter=chapter, projection=projection)
                if not problems:
                    delta = normalize_delta(repaired, chapter, source="llm_repaired",
                                            projection=projection, plan_row=plan_row,
                                            text=text, notes=outcome.degraded)
                    ledger_errors = [i for i in bible.validate_delta(delta) if i.get("level") == "ERROR"]
                    if not ledger_errors:
                        outcome.delta = delta
                        outcome.l0 = repaired.get("l0")
                        outcome.source = "llm_repaired"
                        outcome.degraded.append("extract_repaired:" + "；".join(notes[:4]))
                        return outcome
            else:
                outcome.degraded.append("extract_repair_failed:" + "；".join(notes[:3]))

        reason = outcome.errors[-1] if outcome.errors else "unknown"
        delta = deterministic_delta(chapter, plan_row, projection, reason=reason)
        ledger_errors = [i for i in bible.validate_delta(delta) if i.get("level") == "ERROR"]
        outcome.degraded.append(f"extract_fallback:{reason[:120]}")
        if ledger_errors:
            outcome.delta = None
            outcome.l0 = fallback_l0(chapter, plan_row, reason=reason)
            outcome.source = "none"
            outcome.patch_incomplete = True
            outcome.degraded.append("patch_incomplete：回退增量也未通过校验，本章不写账本")
            return outcome
        outcome.delta = delta
        outcome.l0 = fallback_l0(chapter, plan_row, reason=reason)
        outcome.source = "fallback"
        outcome.patch_incomplete = True
        outcome.degraded.append("patch_incomplete：抽取失败，人物/伏笔增量由章表回填")
        return outcome
