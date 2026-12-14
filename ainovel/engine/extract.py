# ainovel/engine/extract.py
# -*- coding: utf-8 -*-
"""commit 时的增量抽取（v0.2）：LLM 抽取 + JSON schema 校验 + 重试 + 确定性回退。

安全底线：任何一步失败都不写坏账本。
- LLM 输出先过本模块的 schema 校验（比 story_bible.validate_delta 更严：
  人物 id 必须存在、状态字段必须在白名单、伏笔 id 必须存在、L0 摘要必须非空）；
- 校验失败重试一次（把错误原因反馈给模型）；
- 再失败回退到「由章表确定性生成」的最小增量，并标记 source=fallback；
- 回退增量仍要过 story_bible.validate_delta，仍失败就整章不写增量（patch_incomplete）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from ..errors import LLMError, PolicyBlockedError
from ..prompts import templates
from ..store import bible
from ..util import first_json_object

# 允许由本章增量直接改写的角色字段（白名单，避免模型写坏任意键）
ALLOWED_STATE_FIELDS = {
    "status",
    "location",
    "body_state",
    "psychology",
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


def normalize_delta(data: Dict[str, Any], chapter: int) -> Dict[str, Any]:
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
    payload["source"] = "llm"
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
    """由章表与投影生成最小但合法的增量（绝不编造正文里没有的新事实）。"""
    chars = _character_ids(projection)
    cast = plan_row.get("characters_involved") or plan_row.get("cast") or []
    participants: List[str] = []
    for item in cast:
        key = str(item)
        resolved = chars.get(key)
        if resolved and resolved not in participants:
            participants.append(resolved)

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
    advanced: List[Dict[str, Any]] = []
    for op in plan_row.get("foreshadow_ops") or []:
        if not isinstance(op, dict):
            continue
        thread_id = str(op.get("id") or "")
        if thread_id in thread_ids and op.get("op") in ("advance", "payoff", "close"):
            advanced.append({"id": thread_id, "evidence": f"第{chapter}章推进"})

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
        "threads": {"opened": [], "advanced": advanced, "closed": []},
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
            problems = validate_extraction(data, chapter=chapter, projection=projection)
            if problems:
                outcome.errors.append("schema:" + "；".join(problems[:6]))
                outcome.degraded.append("extract_schema_invalid")
                continue

            delta = normalize_delta(data, chapter)
            ledger_errors = [i for i in bible.validate_delta(delta) if i.get("level") == "ERROR"]
            if ledger_errors:
                outcome.errors.append("ledger:" + str(ledger_errors[:3]))
                outcome.degraded.append("extract_ledger_invalid")
                continue
            outcome.delta = delta
            outcome.l0 = data.get("l0")
            outcome.source = "llm"
            return outcome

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
        return outcome
