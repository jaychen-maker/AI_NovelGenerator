# ainovel/engine/stages.py
# -*- coding: utf-8 -*-
"""反向扩写六阶段（v0.2）：S1 种子 → S2 梗概 → S3 人物 → S4 世界观 →
S5 分卷详纲 → S6 章表，全部接 architect 角色链。

- 每个阶段先尝试 architect 模型（严格 JSON + 字段校验），失败或未配置时
  回退到确定性模板，保证离线可跑；
- 产物都是独立 JSON（outline/*.json、story_bible/*.json），可直接手改；
- 单阶段可 `force` 重跑，互不连带；每次运行的来源与降级原因写进
  outline/stage_state.json。
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

from ..domain import LLMRequest
from ..errors import LLMError, PolicyBlockedError, ProjectError
from ..llm.roles import default_roles, default_style_profile, mock_roles
from ..prompts import templates
from ..quality import rules as rule_checks
from ..store import bible
from ..store.project import DEFAULT_SETTINGS, ProjectStore, SCHEMA_VERSION
from ..util import atomic_write_json, first_json_object, now_iso, read_json
from .indexer import index_meta

STAGES = ("seed", "premise", "cast", "world", "volume_outline", "chapter_table")

DEMO_CAST: List[Dict[str, Any]] = [
    {
        "id": "C-001",
        "name": "沈砚",
        "aliases": ["沈三"],
        "role": "protagonist",
        "status": "alive",
        "location": "青石巷顾宅",
        "description": "顾宅账房，二十六岁，父亲死后接下账目，习惯把话听完再开口。",
        "body_state": "右臂旧伤，阴雨天发紧",
        "psychology": "对苏明远既依赖又提防",
        "inventory": [
            {"item": "寒铁匕首", "state": "断裂", "description": "父亲遗物，刃身从中段断开", "since_chapter": 2},
            {"item": "铜钥匙", "state": "normal", "description": "书房唯一的钥匙", "since_chapter": 1},
        ],
    },
    {
        "id": "C-002",
        "name": "苏明远",
        "aliases": ["苏老板"],
        "role": "rival",
        "status": "alive",
        "location": "青石巷顾宅",
        "description": "沈崇旧日同僚，如今替顾家管外账，袖口常年沾着檀香。",
        "body_state": "",
        "psychology": "试探沈砚知道多少",
        "inventory": [],
    },
    {
        "id": "C-003",
        "name": "阿棠",
        "aliases": ["棠姐"],
        "role": "ally",
        "status": "alive",
        "location": "青石巷顾宅",
        "description": "顾宅厨娘，耳朵灵，替沈砚留意宅中动静。",
        "body_state": "",
        "psychology": "护着沈砚，但有些事瞒着他",
        "inventory": [],
    },
    {
        "id": "C-004",
        "name": "沈崇",
        "aliases": ["沈父"],
        "role": "father",
        "status": "dead",
        "location": "城外义庄",
        "description": "沈砚之父，账房旧主，三个月前死在书房。",
        "body_state": "已入殓",
        "psychology": "",
        "inventory": [],
    },
]

DEMO_RULES: List[Dict[str, Any]] = [
    ("W-R001", "死者不能被普通手段复活；出现只能是回忆、尸体或遗物。", "法则"),
    ("W-R002", "入夜后青石巷宵禁，街上无行人，只有巡夜更声。", "时间"),
    ("W-R003", "寒铁锻造至少三日；新断口必有锉痕，旧断口发暗。", "设定"),
    ("W-R004", "顾宅书房只有一把钥匙，钥匙始终在沈砚身上。", "设定"),
    ("W-R005", "檀香只随南洋商船入城，本城半年只到过一批。", "设定"),
]

DEMO_GEOGRAPHY: List[Dict[str, Any]] = [
    {"id": "W-G001", "name": "青石巷顾宅", "description": "两进院落，前院账房，后院柴房与厨房。"},
    {"id": "W-G002", "name": "城外义庄", "description": "停灵之处，沈崇的棺木停在这里。"},
]

DEMO_THREADS: List[Dict[str, Any]] = [
    {
        "id": "T-001",
        "kind": "foreshadow",
        "title": "檀香信",
        "detail": "匿名威胁信带檀香味，与苏明远袖口一致。",
        "setup_chapter": 1,
        "due": [3, 5],
    },
    {
        "id": "T-002",
        "kind": "foreshadow",
        "title": "断刃",
        "detail": "父亲遗物寒铁匕首从中段断裂，断口有新锉痕。",
        "setup_chapter": 2,
        "due": [5, 8],
    },
]

_DEMO_CHAPTER_TEMPLATES: List[Dict[str, Any]] = [
    {
        "title": "檀香",
        "goal": "沈砚收到匿名威胁信，确认信纸上的檀香味",
        "conflict": "要不要把信交给苏明远",
        "turn": "信纸的香味与苏明远袖口一致",
        "hook": "苏明远袖口沾着同样的檀香",
        "characters_involved": ["沈砚", "阿棠"],
        "location": "青石巷顾宅",
        "key_items": ["檀香信"],
        "slot": "黄昏",
    },
    {
        "title": "断刃",
        "goal": "沈砚查父亲匕首断裂的原因",
        "conflict": "阿棠藏着半句真话不肯说完",
        "turn": "断口上有新锉痕，匕首是被人为弄断的",
        "hook": "柴房里多了一只不属于顾宅的木箱",
        "characters_involved": ["沈砚", "阿棠"],
        "location": "青石巷顾宅",
        "key_items": ["寒铁匕首"],
        "slot": "清晨",
    },
    {
        "title": "试探",
        "goal": "沈砚当面试探苏明远",
        "conflict": "苏明远反问沈砚知道多少",
        "turn": "苏明远承认昨夜到过书房",
        "hook": "苏明远临走时看了一眼书房那把锁",
        "characters_involved": ["沈砚", "苏明远"],
        "location": "青石巷顾宅",
        "key_items": ["铜钥匙"],
        "slot": "黄昏",
    },
]


def _story_time(index: int) -> str:
    """保证章与章之间时间单调递增（供时间倒退规则使用）。"""
    day = index // 2 + 1
    slot = _DEMO_CHAPTER_TEMPLATES[(index - 1) % len(_DEMO_CHAPTER_TEMPLATES)]["slot"]
    return f"第{day}日 {slot}"


def _deterministic_seed(seed_text: str, genre: str, *, demo: bool = False) -> Dict[str, Any]:
    logline = (seed_text or "").strip().replace("\n", " ")[:200]
    if demo:
        if not logline:
            logline = "账房沈砚收到一封带檀香味的匿名信，父亲之死另有隐情。"
        return {
            "schema_version": 1,
            "logline": logline,
            "protagonist": "沈砚",
            "desire": "查清父亲死亡的真相，把顾家的账目握在自己手里",
            "obstacle": "苏明远掌握外账与父亲旧日关系，且不断试探他的底线",
            "unique_setting": "檀香只随南洋商船入城，香味成为串联线索的物证",
            "genre": genre,
            "risk_level": "low",
            "created_at": now_iso(),
        }
    # 非 demo：只用用户种子推导，绝不引入内置示例人物/地点
    if not logline:
        logline = "一个普通人在旧城被卷进一桩旧案，必须在真相与安稳之间做出选择。"
    return {
        "schema_version": 1,
        "logline": logline,
        "protagonist": "主角",
        "desire": "查清旧案真相",
        "obstacle": "对手掌握关键证据并不断试探",
        "unique_setting": logline[:40],
        "genre": genre,
        "risk_level": "low",
        "created_at": now_iso(),
    }


def _deterministic_premise(seed: Dict[str, Any], genre: str, *, demo: bool = False) -> Dict[str, Any]:
    if demo:
        premise = (
            "沈砚接手顾家账房后收到一封匿名威胁信，信纸带檀香味。他先怀疑外账管事苏明远，"
            "又发现父亲留下的寒铁匕首被人为折断、断口有新锉痕。阿棠欲言又止，宅中木箱来路不明。"
            "中段沈砚以查账为名试探苏明远，反被对方点破他在翻父亲的旧信，二人从暗斗转为明争；"
            "父亲之死从“急病”变成“灭口”，沈砚也第一次动手。终局他必须在交出账本换平安与"
            "揭开真相之间选择，而檀香味的来源会把他引向比苏明远更高的一层人。"
        )
    else:
        logline = str(seed.get("logline") or "").strip() or "一个普通人被卷进旧案"
        premise = (
            f"{logline}。故事从中段的一次试探开始：主角先被误导，再发现关键物证，"
            "与对手从暗斗转为明争。中段代价具体化，主角第一次主动出手；终局他必须在"
            "公开真相与保住身边人之间选择，而旧案的源头会指向比对手更高的一层人。"
        )
    return {
        "schema_version": 1,
        "premise": premise,
        "themes": ["隐忍与爆发", "信任的价格", "未说完的话"],
        "compass": "终局方向：主角拿到完整证据并指认真凶，代价是失去现有的位置；长线：旧案源头与身边人的隐瞒。",
        "tone": "冷硬悬疑，克制的第三人称限知",
        "genre": genre,
        "created_at": now_iso(),
    }


def _deterministic_cast(*, demo: bool = False) -> List[Dict[str, Any]]:
    if demo:
        return [dict(item) for item in DEMO_CAST]
    return [
        {"id": "C-001", "name": "主角", "aliases": [], "role": "protagonist", "status": "alive",
         "location": "", "description": "谨慎，习惯先听完再开口。", "body_state": "",
         "psychology": "想查清旧案，又怕连累身边人", "inventory": []},
        {"id": "C-002", "name": "对手", "aliases": [], "role": "rival", "status": "alive",
         "location": "", "description": "掌握关键证据，不断试探主角底线。", "body_state": "",
         "psychology": "试探主角知道多少", "inventory": []},
    ]


def _deterministic_world(*, demo: bool = False) -> Dict[str, List[Dict[str, Any]]]:
    if demo:
        return {
            "rules": [bible.make_rule(rid, statement, rule_type=rule_type, hard=True)
                      for rid, statement, rule_type in DEMO_RULES],
            "geography": [dict(item) for item in DEMO_GEOGRAPHY],
        }
    return {
        "rules": [
            bible.make_rule("W-R001", "入夜后旧城宵禁，街上只有巡夜人。", rule_type="时间", hard=True),
            bible.make_rule("W-R002", "关键物证只有一件，且不可复制。", rule_type="设定", hard=True),
        ],
        "geography": [{"id": "W-G001", "name": "旧城", "description": "两进院落与一条石街。"}],
    }


def _deterministic_volumes(chapters: int, *, demo: bool = False,
                           logline: str = "") -> Dict[str, Any]:
    total = max(chapters, 12)
    goal = "查清父亲死因，站稳账房的位置" if demo else \
        (f"围绕「{str(logline)[:36]}」推进第一阶段，闭合一条因果线" if logline
         else "推进第一阶段主线，闭合一条因果线")
    return {
        "schema_version": 1,
        "volumes": [
            {
                "id": "V1",
                "title": "第一卷 檀香" if demo else "第一卷",
                "goal": goal,
                "chapter_range": [1, total],
                "status": "detailed",
            }
        ],
        "created_at": now_iso(),
    }


def _deterministic_arcs(chapters: int, *, demo: bool = False,
                        logline: str = "") -> Dict[str, Any]:
    total = max(chapters, 12)
    goal = "从匿名信查到苏明远，再查到他背后的人" if demo else \
        (f"从起点推进到「{str(logline)[:32]}」的第一层真相" if logline
         else "从起点推进到第一层真相")
    return {
        "schema_version": 1,
        "arcs": [
            {
                "id": "A1",
                "volume_id": "V1",
                "goal": goal,
                "chapter_range": [1, total],
                "status": "detailed",
            }
        ],
        "created_at": now_iso(),
    }


def _chapter_foreshadow_ops(chapter: int, hook: str, title: str) -> List[Dict[str, Any]]:
    """非 demo 项目的确定性伏笔安排：本章 plant 一条，上一章 advance，三章前 payoff。"""
    ops: List[Dict[str, Any]] = []
    if chapter > 3:
        ops.append({"id": f"T-{chapter - 3:03d}", "op": "payoff"})
    if chapter > 1:
        ops.append({"id": f"T-{chapter - 1:03d}", "op": "advance"})
    ops.append({"id": f"T-{chapter:03d}", "op": "plant",
                "title": (hook or title or f"第{chapter}章线索")[:24]})
    return ops


def _deterministic_chapters(chapters: int, words_per_chapter: int, *, demo: bool = False,
                            cast: Optional[List[str]] = None,
                            location: str = "") -> List[Dict[str, Any]]:
    """确定性章表：demo 项目用内置示例，其余项目只用 cast/location 推导，不含内置样例。"""
    plans: List[Dict[str, Any]] = []
    cast_names = [str(name) for name in (cast or ([] if not demo else ["沈砚", "苏明远", "阿棠"]))]
    if not cast_names:
        cast_names = ["主角", "对手"]
    for index in range(1, chapters + 1):
        if demo:
            template = _DEMO_CHAPTER_TEMPLATES[(index - 1) % len(_DEMO_CHAPTER_TEMPLATES)]
            repeat = (index - 1) // len(_DEMO_CHAPTER_TEMPLATES)
            title = template["title"] if repeat == 0 else f"{template['title']}·{repeat + 1}"
            goal, conflict = template["goal"], template["conflict"]
            turn, hook = template["turn"], template["hook"]
            involved = list(template["characters_involved"])
            loc = template["location"]
            items = list(template["key_items"])
            ops = [{"id": "T-001", "op": "plant" if index == 1 else "advance"}]
        else:
            lead = cast_names[0]
            rival = cast_names[1] if len(cast_names) > 1 else "对手"
            title = f"第{index}章"
            goal = f"{lead}推进第 {index} 个转折"
            conflict = f"{lead}与{rival}围绕线索的试探"
            turn = "试探被识破，线索指向意料之外的人"
            hook = f"第{index}章末尾出现新的物证"
            involved = cast_names[:2]
            loc = location or "旧城"
            items = ["线索"]
            ops = _chapter_foreshadow_ops(index, hook, title)
        plans.append({
            "chapter": index,
            "volume": 1,
            "arc": 1,
            "title": title,
            "goal": goal,
            "conflict": conflict,
            "turn": turn,
            "hook": hook,
            "emotion_curve": ["压抑", "紧绷", "决断"],
            "pov": "C-001",
            "characters_involved": involved,
            "key_items": items,
            "location": loc,
            "story_time": _story_time(index),
            "word_target": words_per_chapter,
            "foreshadow_ops": ops,
            "hook_type": "物件",
            "status": "planned",
        })
    return plans


# --------------------------------------------------------------------------- 阶段状态


def _stage_state(store: ProjectStore) -> Dict[str, Any]:
    return read_json(os.path.join(store.paths.outline_dir, "stage_state.json"), {}) or {"stages": {}}


def _record_stage(store: ProjectStore, stage: str, *, source: str, path: str = "",
                  degraded: Optional[List[str]] = None, extra: Optional[Dict[str, Any]] = None) -> None:
    state = _stage_state(store)
    stages = state.setdefault("stages", {})
    stages[stage] = {
        "source": source,
        "path": path,
        "degraded": list(degraded or []),
        "updated_at": now_iso(),
        **(extra or {}),
    }
    state["updated_at"] = now_iso()
    atomic_write_json(os.path.join(store.paths.outline_dir, "stage_state.json"), state)


# --------------------------------------------------------------------------- architect 调用


def _call_architect(store: ProjectStore, router: Any, stage: str, prompt: str,
                    fallback: Dict[str, Any], *, chapters: int,
                    words_per_chapter: int) -> Tuple[Optional[Dict[str, Any]], str, List[str]]:
    """调用 architect 角色；任何失败都返回 (None, "deterministic", 降级原因)。"""
    if router is None:
        return None, "deterministic", []
    request = LLMRequest(
        role="architect",
        task="architect",
        system=templates.SYSTEM_ARCHITECT,
        user=prompt,
        chapter=0,
        expect_json=True,
        meta={
            "stage": stage,
            "fallback": fallback,
            "chapters": chapters,
            "words_per_chapter": words_per_chapter,
            "seed_text": store.seed_text()[:400],
        },
    )
    try:
        response = router.call(request)
    except PolicyBlockedError:
        return None, "deterministic", ["architect_policy_blocked"]
    except LLMError as error:
        return None, "deterministic", [f"architect_failed:{error.kind}"]
    data = first_json_object(getattr(response, "text", "") or "")
    if not isinstance(data, dict):
        return None, "deterministic", ["architect_invalid_json"]
    return data, "llm", []


def _normalize_characters(raw: Any, fallback: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    notes: List[str] = []
    characters: List[Dict[str, Any]] = []
    if not isinstance(raw, list):
        return [dict(item) for item in fallback], ["architect_cast_not_list"]
    seen_ids = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict) or not str(item.get("name") or "").strip():
            notes.append(f"character[{index}]_missing_name")
            continue
        char_id = str(item.get("id") or f"C-{index + 1:03d}")
        if char_id in seen_ids:
            notes.append(f"character[{index}]_duplicate_id")
            continue
        seen_ids.add(char_id)
        inventory = [
            {"item": str(inv.get("item")), "state": str(inv.get("state") or "normal"),
             "description": str(inv.get("description") or "")}
            for inv in (item.get("inventory") or [])
            if isinstance(inv, dict) and inv.get("item")
        ]
        character = bible.make_character(
            char_id,
            str(item["name"]).strip(),
            aliases=[str(a) for a in (item.get("aliases") or [])],
            status=str(item.get("status") or "alive"),
            location=str(item.get("location") or ""),
            description=str(item.get("description") or ""),
            body_state=str(item.get("body_state") or ""),
            psychology=str(item.get("psychology") or ""),
            role=str(item.get("role") or ""),
            inventory=inventory,
            first_chapter=1,
        )
        character["source"] = "architect"
        characters.append(character)
    if len(characters) < 2:
        return [dict(item) for item in fallback], notes + ["architect_cast_incomplete"]
    return characters, notes


def _normalize_rules(raw: Any, fallback: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[str]]:
    notes: List[str] = []
    rules: List[Dict[str, Any]] = []
    if isinstance(raw, list):
        for index, item in enumerate(raw):
            if not isinstance(item, dict) or not str(item.get("statement") or "").strip():
                notes.append(f"rule[{index}]_missing_statement")
                continue
            rules.append(bible.make_rule(
                str(item.get("id") or f"W-R{index + 1:03d}"),
                str(item["statement"]).strip(),
                rule_type=str(item.get("type") or "设定"),
                hard=bool(item.get("hard", True)),
            ))
    if not rules:
        return [dict(item) for item in fallback], [], notes + ["architect_world_incomplete"]
    return rules, [], notes


def _normalize_volumes(raw: Dict[str, Any], chapters: int, *, demo: bool = False,
                       logline: str = "") -> Tuple[Dict[str, Any], Dict[str, Any], List[str]]:
    notes: List[str] = []
    volumes: List[Dict[str, Any]] = []
    for index, item in enumerate(raw.get("volumes") or []):
        if not isinstance(item, dict) or not str(item.get("title") or "").strip():
            notes.append(f"volume[{index}]_missing_title")
            continue
        rng = item.get("chapter_range") or [1, max(chapters, 12)]
        try:
            start, end = int(rng[0]), int(rng[1])
        except (TypeError, ValueError, IndexError):
            notes.append(f"volume[{index}]_bad_range")
            continue
        if end < start:
            start, end = min(start, end), max(start, end)
        volumes.append({
            "id": str(item.get("id") or f"V{index + 1}"),
            "title": str(item["title"]).strip(),
            "goal": str(item.get("goal") or ""),
            "chapter_range": [start, end],
            "status": str(item.get("status") or "detailed"),
        })
    if not volumes:
        return (_deterministic_volumes(chapters, demo=demo, logline=logline),
                _deterministic_arcs(chapters, demo=demo, logline=logline),
                notes + ["architect_volumes_incomplete"])

    arcs: List[Dict[str, Any]] = []
    for index, item in enumerate(raw.get("arcs") or []):
        if not isinstance(item, dict):
            continue
        rng = item.get("chapter_range") or volumes[0]["chapter_range"]
        try:
            start, end = int(rng[0]), int(rng[1])
        except (TypeError, ValueError, IndexError):
            start, end = volumes[0]["chapter_range"]
        arcs.append({
            "id": str(item.get("id") or f"A{index + 1}"),
            "volume_id": str(item.get("volume_id") or volumes[0]["id"]),
            "goal": str(item.get("goal") or ""),
            "chapter_range": [start, end],
            "status": str(item.get("status") or "detailed"),
        })
    if not arcs:
        arcs = [{
            "id": "A1",
            "volume_id": volumes[0]["id"],
            "goal": "主线推进",
            "chapter_range": list(volumes[0]["chapter_range"]),
            "status": "detailed",
        }]
    return {"schema_version": 1, "volumes": volumes}, {"schema_version": 1, "arcs": arcs}, notes


def _normalize_chapters(raw: Any, count: int, words_per_chapter: int,
                        *, source: str, demo: bool = False,
                        cast: Optional[List[str]] = None,
                        location: str = "") -> Tuple[List[Dict[str, Any]], List[str]]:
    """只接受模型真正给出的章节，绝不用内置样例补足缺失章（v0.7.1）。"""
    notes: List[str] = []
    plans: List[Dict[str, Any]] = []
    rows = raw if isinstance(raw, list) else []
    if not isinstance(raw, list):
        notes.append("chapter_table_not_list")
    cast_names = [str(name) for name in (cast or ([] if not demo else ["沈砚", "苏明远", "阿棠"]))]
    if not cast_names:
        cast_names = ["主角", "对手"]
    previous_time = None
    for index in range(1, count + 1):
        if index - 1 >= len(rows):
            break
        item = rows[index - 1] if isinstance(rows[index - 1], dict) else {}
        if not item:
            notes.append(f"chapter_{index}_empty")
        title = str(item.get("title") or "").strip() or f"第{index}章"
        goal = str(item.get("goal") or "").strip() or title
        base: Dict[str, Any] = {
            "chapter": index,
            "volume": 1,
            "arc": 1,
            "title": title,
            "goal": goal,
            "conflict": str(item.get("conflict") or "").strip(),
            "turn": str(item.get("turn") or "").strip(),
            "hook": str(item.get("hook") or "").strip(),
            "emotion_curve": ["压抑", "紧绷", "决断"],
            "pov": str(item.get("pov") or "C-001"),
            "characters_involved": cast_names[:2],
            "key_items": [],
            "location": str(item.get("location") or location or "旧城"),
            "story_time": _story_time(index),
            "word_target": words_per_chapter,
            "hook_type": "物件",
            "status": "planned",
            "source": source,
        }
        for key in ("conflict", "turn", "hook"):
            if not base[key]:
                notes.append(f"chapter_{index}_missing_{key}")
        if isinstance(item.get("characters_involved"), list) and item["characters_involved"]:
            base["characters_involved"] = [str(name) for name in item["characters_involved"]]
        if isinstance(item.get("key_items"), list) and item["key_items"]:
            base["key_items"] = [str(name) for name in item["key_items"]]
        if item.get("word_target"):
            try:
                base["word_target"] = max(200, int(item["word_target"]))
            except (TypeError, ValueError):
                notes.append(f"chapter_{index}_bad_word_target")

        story_time = str(item.get("story_time") or "").strip()
        parsed = rule_checks.parse_story_time(story_time) if story_time else None
        if story_time and parsed is None:
            notes.append(f"chapter_{index}_story_time_invalid")
        if parsed is None:
            story_time = _story_time(index)
        elif previous_time is not None and parsed <= previous_time:
            notes.append(f"chapter_{index}_story_time_regression")
            story_time = _story_time(index)
        base["story_time"] = story_time
        previous_time = rule_checks.parse_story_time(story_time)

        ops = item.get("foreshadow_ops")
        if isinstance(ops, list) and any(isinstance(op, dict) and op.get("id") for op in ops):
            base["foreshadow_ops"] = [op for op in ops if isinstance(op, dict) and op.get("id")]
        else:
            base["foreshadow_ops"] = _chapter_foreshadow_ops(index, base["hook"], title)
        plans.append(base)
    if len(plans) < count:
        notes.append(f"chapter_table_short:{len(plans)}/{count}")
    return plans, notes


# --------------------------------------------------------------------------- 入口


def _write_stage(store: ProjectStore, name: str, payload: Dict[str, Any]) -> str:
    path = os.path.join(store.paths.outline_dir, name)
    atomic_write_json(path, payload)
    return path


def run_stage(store: ProjectStore, stage: str, *, chapters: int = 3,
              words_per_chapter: int = 1200, genre: str = "悬疑",
              router: Any = None, force: bool = False,
              demo: Optional[bool] = None) -> Dict[str, Any]:
    """执行一个反向扩写阶段；已存在产物时默认复用（可 force 重算）。

    demo=None 时读项目标记：只有显式 `--demo` 创建的临时项目才允许内置示例
    人物/地点/章表；真实项目缺少模型输出时明确报错，绝不用样例填充。
    """
    if stage not in STAGES:
        raise ProjectError(f"未知阶段：{stage}；可选：{', '.join(STAGES)}")
    store.ensure_layout()
    demo = store.is_demo() if demo is None else bool(demo)
    seed_text = store.seed_text()

    if stage == "seed":
        path = os.path.join(store.paths.outline_dir, "seed.json")
        if os.path.exists(path) and not force:
            source = (_stage_state(store)["stages"].get(stage) or {}).get("source") or "existing"
            return {"stage": stage, "path": path, "reused": True, "source": source}
        fallback = _deterministic_seed(seed_text, genre, demo=demo)
        data, source, degraded = _call_architect(
            store, router, stage,
            templates.architect_seed_prompt(seed_text, genre, chapters, words_per_chapter),
            fallback, chapters=chapters, words_per_chapter=words_per_chapter,
        )
        payload = dict(fallback)
        if source == "llm":
            if not str((data or {}).get("logline") or "").strip():
                source = "deterministic"
                degraded.append("architect_seed_invalid")
            else:
                for key in ("logline", "protagonist", "desire", "obstacle", "unique_setting",
                            "risk_level"):
                    if (data or {}).get(key):
                        payload[key] = data[key]
        payload.update({"schema_version": 1, "genre": genre, "source": source,
                        "created_at": payload.get("created_at") or now_iso()})
        written = _write_stage(store, "seed.json", payload)
        _record_stage(store, stage, source=source, path=written, degraded=degraded)
        return {"stage": stage, "path": written, "reused": False, "source": source,
                "degraded": degraded}

    if stage == "premise":
        path = os.path.join(store.paths.outline_dir, "premise.json")
        if os.path.exists(path) and not force:
            source = (_stage_state(store)["stages"].get(stage) or {}).get("source") or "existing"
            return {"stage": stage, "path": path, "reused": True, "source": source}
        seed = store.outline_seed() or _deterministic_seed(seed_text, genre, demo=demo)
        fallback = _deterministic_premise(seed, genre, demo=demo)
        data, source, degraded = _call_architect(
            store, router, stage, templates.architect_premise_prompt(seed, genre), fallback,
            chapters=chapters, words_per_chapter=words_per_chapter,
        )
        payload = dict(fallback)
        if source == "llm":
            if not str((data or {}).get("premise") or "").strip():
                source = "deterministic"
                degraded.append("architect_premise_invalid")
            else:
                for key in ("premise", "themes", "compass", "tone"):
                    if (data or {}).get(key):
                        payload[key] = data[key]
        payload.update({"schema_version": 1, "genre": genre, "source": source,
                        "created_at": payload.get("created_at") or now_iso()})
        written = _write_stage(store, "premise.json", payload)
        _record_stage(store, stage, source=source, path=written, degraded=degraded)
        return {"stage": stage, "path": written, "reused": False, "source": source,
                "degraded": degraded}

    if stage == "cast":
        docs = bible.load_bible_docs(store.root) if bible.bible_exists(store.root) else None
        if docs and docs["characters"].get("characters") and not force:
            source = (_stage_state(store)["stages"].get(stage) or {}).get("source") or "existing"
            return {"stage": stage, "reused": True, "source": source,
                    "characters": len(docs["characters"]["characters"])}
        fallback = _deterministic_cast(demo=demo)
        seed = store.outline_seed() or _deterministic_seed(seed_text, genre, demo=demo)
        premise = store.outline_premise() or _deterministic_premise(seed, genre, demo=demo)
        data, source, degraded = _call_architect(
            store, router, stage, templates.architect_cast_prompt(seed, premise, chapters),
            {"characters": fallback}, chapters=chapters, words_per_chapter=words_per_chapter,
        )
        characters = fallback
        if source == "llm":
            characters, notes = _normalize_characters((data or {}).get("characters"), fallback)
            degraded.extend(notes)
            if notes and characters == fallback:
                source = "deterministic"
        if force and docs:
            docs["characters"]["characters"] = characters
            bible.save_bible_docs(store.root, docs)
        else:
            _ensure_bible(store, characters=characters, rules=[], threads=[], plan=[], merge=True)
        written = _write_stage(store, "cast.json", {"characters": characters, "source": source})
        _record_stage(store, stage, source=source, path=written, degraded=degraded,
                      extra={"characters": len(characters)})
        return {"stage": stage, "reused": False, "characters": len(characters),
                "source": source, "degraded": degraded, "path": written}

    if stage == "world":
        docs = bible.load_bible_docs(store.root) if bible.bible_exists(store.root) else None
        if docs and docs["world"].get("rules") and not force:
            source = (_stage_state(store)["stages"].get(stage) or {}).get("source") or "existing"
            return {"stage": stage, "reused": True, "source": source,
                    "rules": len(docs["world"]["rules"])}
        fallback_world = _deterministic_world(demo=demo)
        fallback_rules = fallback_world["rules"]
        fallback_geography = fallback_world["geography"]
        seed = store.outline_seed() or _deterministic_seed(seed_text, genre, demo=demo)
        premise = store.outline_premise() or _deterministic_premise(seed, genre, demo=demo)
        data, source, degraded = _call_architect(
            store, router, stage, templates.architect_world_prompt(seed, premise),
            {"rules": fallback_rules, "geography": fallback_geography},
            chapters=chapters, words_per_chapter=words_per_chapter,
        )
        rules, geography = fallback_rules, fallback_geography
        if source == "llm":
            rules, _ignored, notes = _normalize_rules((data or {}).get("rules"), fallback_rules)
            degraded.extend(notes)
            if notes and rules == fallback_rules:
                source = "deterministic"
            candidate = (data or {}).get("geography")
            if isinstance(candidate, list) and candidate:
                normalized = [
                    {"id": str(item.get("id") or f"W-G{idx + 1:03d}"),
                     "name": str(item.get("name") or "").strip(),
                     "description": str(item.get("description") or "")}
                    for idx, item in enumerate(candidate)
                    if isinstance(item, dict) and str(item.get("name") or "").strip()
                ]
                if normalized:
                    geography = normalized
        if force and docs:
            docs["world"]["rules"] = rules
            docs["world"]["geography"] = geography
            bible.save_bible_docs(store.root, docs)
        else:
            _ensure_bible(store, characters=[], rules=rules, threads=[], plan=[],
                          geography=geography, merge=True)
        written = _write_stage(store, "world.json",
                               {"rules": rules, "geography": geography, "source": source})
        _record_stage(store, stage, source=source, path=written, degraded=degraded,
                      extra={"rules": len(rules)})
        return {"stage": stage, "reused": False, "rules": len(rules), "source": source,
                "degraded": degraded, "path": written}

    if stage == "volume_outline":
        volumes_path = os.path.join(store.paths.outline_dir, "volumes.json")
        arcs_path = os.path.join(store.paths.outline_dir, "arcs.json")
        if os.path.exists(volumes_path) and os.path.exists(arcs_path) and not force:
            source = (_stage_state(store)["stages"].get(stage) or {}).get("source") or "existing"
            return {"stage": stage, "reused": True, "source": source}
        seed = store.outline_seed() or _deterministic_seed(seed_text, genre, demo=demo)
        premise = store.outline_premise() or _deterministic_premise(seed, genre, demo=demo)
        logline = str(seed.get("logline") or "")
        fallback_volumes = _deterministic_volumes(chapters, demo=demo, logline=logline)
        fallback_arcs = _deterministic_arcs(chapters, demo=demo, logline=logline)
        data, source, degraded = _call_architect(
            store, router, stage, templates.architect_volumes_prompt(seed, premise),
            {"volumes": fallback_volumes["volumes"], "arcs": fallback_arcs["arcs"]},
            chapters=chapters, words_per_chapter=words_per_chapter,
        )
        volumes, arcs = fallback_volumes, fallback_arcs
        if source == "llm":
            volumes, arcs, notes = _normalize_volumes(data or {}, chapters, demo=demo,
                                                      logline=logline)
            degraded.extend(notes)
            if notes and volumes == fallback_volumes:
                source = "deterministic"
        volumes = {**volumes, "source": source, "created_at": volumes.get("created_at") or now_iso()}
        arcs = {**arcs, "source": source, "created_at": arcs.get("created_at") or now_iso()}
        _write_stage(store, "volumes.json", volumes)
        written = _write_stage(store, "arcs.json", arcs)
        _record_stage(store, stage, source=source, path=written, degraded=degraded)
        return {"stage": stage, "reused": False, "source": source, "degraded": degraded,
                "volumes": len(volumes.get("volumes") or [])}

    # chapter_table
    if os.path.exists(store.paths.chapters_json) and not force:
        source = (_stage_state(store)["stages"].get(stage) or {}).get("source") or "existing"
        return {"stage": stage, "reused": True, "source": source,
                "chapters": len(store.chapter_plans())}
    seed = store.outline_seed() or _deterministic_seed(seed_text, genre, demo=demo)
    cast_names = _project_cast_names(store, demo=demo)
    location = _project_location(store, demo=demo)
    plans: List[Dict[str, Any]] = []
    source = "deterministic"
    degraded: List[str] = []
    if router is None:
        # 显式离线（use_llm=False）：确定性模板；非 demo 项目只用 cast/location 推导
        plans = _deterministic_chapters(chapters, words_per_chapter, demo=demo,
                                        cast=cast_names, location=location)
        if not demo:
            degraded.append("chapter_table_offline：未调用模型，按章表模板生成")
    else:
        last_count = 0
        for attempt in (1, 2):
            prefix = "" if attempt == 1 else "retry:"
            data, call_source, notes = _call_architect(
                store, router, stage,
                templates.architect_chapters_prompt(seed, store.outline_volumes(), chapters),
                {}, chapters=chapters, words_per_chapter=words_per_chapter,
            )
            degraded.extend(prefix + note for note in notes)
            if call_source != "llm":
                degraded.append(f"{prefix}chapter_table_no_llm_output")
                continue
            candidate, norm_notes = _normalize_chapters(
                (data or {}).get("chapters"), chapters, words_per_chapter,
                source="llm", demo=demo, cast=cast_names, location=location)
            degraded.extend(prefix + note for note in norm_notes)
            last_count = len(candidate)
            plans = candidate
            if last_count >= chapters:
                source = "llm"
                break
        if source != "llm" or len(plans) < chapters:
            if demo:
                # demo 项目才允许用内置样例补足（只出现在显式 --demo 的临时项目）
                plans = _deterministic_chapters(chapters, words_per_chapter, demo=True,
                                                cast=cast_names, location=location)
                source = "deterministic"
                degraded.append("chapter_table_demo_fallback：demo 项目用内置样例补足")
            else:
                raise ProjectError(
                    f"章表只生成 {last_count} 章，需要 {chapters} 章；"
                    "已重试一次仍不完整，拒绝用内置样例填充（请换更强的模型，"
                    "或用 --demo 跑离线示例）"
                )
    plans = plans[:chapters]
    store.save_outline(plans, meta={"volume": 1, "arc": 1, "generated_by": "ainovel/stages",
                                    "source": source})
    docs = bible.load_bible_docs(store.root) if bible.bible_exists(store.root) else None
    name_to_id = {char["name"]: char["id"]
                  for char in ((docs or {}).get("characters", {}).get("characters") or [])}
    threads: List[Dict[str, Any]] = []
    if demo:
        threads = [bible.make_thread(t["id"], t["title"], detail=t["detail"],
                                     setup_chapter=t["setup_chapter"], due=t["due"])
                   for t in DEMO_THREADS]
    else:
        seen: set = set()
        for plan in plans:
            for op in plan.get("foreshadow_ops") or []:
                thread_id = str(op.get("id") or "")
                if op.get("op") != "plant" or not thread_id or thread_id in seen:
                    continue
                seen.add(thread_id)
                threads.append(bible.make_thread(
                    thread_id, str(op.get("title") or plan.get("hook") or plan["title"])[:40],
                    detail=str(plan.get("hook") or ""),
                    setup_chapter=int(plan["chapter"]),
                    due=[int(plan["chapter"]) + 2, int(plan["chapter"]) + 4],
                ))
    entries = []
    for plan in plans:
        ops = [op for op in (plan.get("foreshadow_ops") or []) if isinstance(op, dict)]
        entries.append(bible.make_chapter_plan_entry(
            plan["chapter"], title=plan["title"],
            cast=[name_to_id.get(name, name) for name in plan["characters_involved"]],
            location=plan["location"], story_day=None,
            plant=[str(op["id"]) for op in ops if op.get("op") == "plant"],
            advance=[str(op["id"]) for op in ops if op.get("op") == "advance"],
            payoff=[str(op["id"]) for op in ops if op.get("op") in ("payoff", "close", "closed")],
            notes={"goal": plan["goal"], "conflict": plan["conflict"],
                   "turn": plan["turn"], "hook": plan["hook"]},
        ))
    _ensure_bible(store, characters=[], rules=[], threads=threads, plan=entries, merge=True)
    _record_stage(store, stage, source=source, path=store.paths.chapters_json, degraded=degraded,
                  extra={"chapters": len(plans)})
    return {"stage": stage, "reused": False, "chapters": len(plans), "source": source,
            "degraded": degraded}


def _project_cast_names(store: ProjectStore, *, demo: bool = False) -> List[str]:
    if demo:
        return [str(char["name"]) for char in DEMO_CAST]
    if bible.bible_exists(store.root):
        docs = bible.load_bible_docs(store.root)
        names = [str(char.get("name")) for char in (docs["characters"].get("characters") or [])
                 if char.get("name")]
        if names:
            return names
    return ["主角", "对手"]


def _project_location(store: ProjectStore, *, demo: bool = False) -> str:
    if demo:
        return str(DEMO_GEOGRAPHY[0]["name"])
    if bible.bible_exists(store.root):
        docs = bible.load_bible_docs(store.root)
        names = [str(item.get("name")) for item in (docs["world"].get("geography") or [])
                 if item.get("name")]
        if names:
            return names[0]
    return "旧城"


def _ensure_bible(store: ProjectStore, *, characters: List[Dict[str, Any]], rules: List[Dict[str, Any]],
                  threads: List[Dict[str, Any]], plan: List[Dict[str, Any]],
                  geography: Optional[List[Dict[str, Any]]] = None, merge: bool = True) -> None:
    """分阶段补全设定库：已存在的部分不覆盖。"""
    if not bible.bible_exists(store.root):
        bible.init_bible(
            store.root,
            characters=list(characters),
            world_rules=list(rules),
            threads=list(threads),
            chapter_plan=list(plan),
            geography=geography or [],
        )
        return
    if not merge:
        return
    docs = bible.load_bible_docs(store.root)
    changed = False
    if characters and not docs["characters"].get("characters"):
        docs["characters"]["characters"] = characters
        changed = True
    if rules and not docs["world"].get("rules"):
        docs["world"]["rules"] = rules
        changed = True
    if geography and not docs["world"].get("geography"):
        docs["world"]["geography"] = geography
        changed = True
    if threads and not docs["threads"].get("threads"):
        docs["threads"]["threads"] = threads
        changed = True
    if plan and not docs["chapter_plan"].get("chapters"):
        docs["chapter_plan"]["chapters"] = {str(entry["chapter"]): entry for entry in plan}
        changed = True
    if changed:
        bible.save_bible_docs(store.root, docs)


def create_project(
    project_dir: str,
    seed_text: str = "",
    *,
    genre: str = "悬疑",
    chapters: int = 3,
    words_per_chapter: int = 1200,
    provider: str = "mock",
    force: bool = False,
    demo: bool = False,
    bootstrap: bool = True,
) -> Dict[str, Any]:
    """初始化项目：目录、project.json、角色链、文风档案、S1–S6 与设定库。

    demo=True 时（仅 CLI `--demo` 的临时项目）才允许内置示例人物/地点/章表。
    """
    store = ProjectStore(project_dir)
    if store.exists() and not force:
        raise ProjectError(f"{store.root} 已存在项目（project.json）；如需重建请显式 force")
    store.ensure_layout()

    settings = dict(DEFAULT_SETTINGS)
    retrieval = {**DEFAULT_SETTINGS["retrieval"]}
    retrieval["embedding"] = dict(DEFAULT_SETTINGS["retrieval"]["embedding"])
    retrieval["chunking"] = dict(DEFAULT_SETTINGS["retrieval"]["chunking"])
    retrieval["rerank"] = dict(DEFAULT_SETTINGS["retrieval"]["rerank"])
    # mock demo 固定本地向量库，避免测试依赖 chromadb；真实项目默认 auto
    retrieval["backend"] = "local" if provider == "mock" else "auto"
    settings.update(
        {
            "word_target": words_per_chapter,
            "context_window": 32768 if provider == "mock" else 65536,
            "reserved_output": 4096,
            "retrieval": retrieval,
        }
    )
    project = {
        "schema_version": SCHEMA_VERSION,
        "engine_mode": "v2",
        "created_at": now_iso(),
        "title": _derive_title(seed_text),
        "genre": genre,
        "provider": provider,
        "demo": bool(demo),
        "settings": settings,
        "progress": {"chapters": {}, "last_committed_chapter": 0},
        "stats": {"cost_total_usd": 0.0, "tokens_total": 0, "elapsed_ms_total": 0, "chapters": {}},
    }
    store.save(project)

    if seed_text.strip():
        with open(store.paths.seed_md, "w", encoding="utf-8") as f:
            f.write(seed_text.strip() + "\n")
    elif not os.path.exists(store.paths.seed_md):
        with open(store.paths.seed_md, "w", encoding="utf-8") as f:
            f.write((DEMO_SEED if demo else DEFAULT_SEED).strip() + "\n")

    roles = mock_roles("mock-writer") if provider == "mock" else default_roles()
    atomic_write_json(store.paths.roles_json, roles)
    atomic_write_json(store.paths.style_json, default_style_profile())
    atomic_write_json(os.path.join(store.paths.index_dir, "meta.json"), index_meta(store))

    router = None
    if provider == "mock" and not demo:
        from ..llm.mock import MockProvider
        from ..llm.router import RoleRouter

        router = RoleRouter(roles, providers={"mock": MockProvider("mock")})

    results = []
    if bootstrap:
        for stage in STAGES:
            results.append(
                run_stage(store, stage, chapters=chapters, words_per_chapter=words_per_chapter,
                          genre=genre, router=router)
            )

    index_state: Dict[str, Any]
    try:
        from ..retrieval import ensure_index

        index_state = ensure_index(store)
    except Exception as error:  # 索引失败不能阻断项目初始化
        index_state = {"ok": False, "reason": f"{type(error).__name__}: {error}"}
    return {"project_dir": store.root, "settings": settings, "stages": results,
            "index": index_state}


def _derive_title(seed_text: str) -> str:
    first = (seed_text or "").strip().splitlines()
    line = first[0].strip().lstrip("#").strip() if first else ""
    return line[:24] or "未命名长篇"


DEFAULT_SEED = """# 旧案

一个在旧城做账的年轻人接手一桩旧账，发现一封没有署名的信。信上的日期
与一桩旧案对不上。他先怀疑管外账的同事，又发现关键物证被人动过。入夜后
旧城宵禁，街上只有巡夜人的脚步。
"""

DEMO_SEED = """# 檀香

账房沈砚在父亲死后接手顾家账目。第一日黄昏，他在书房发现一封匿名信，
信纸带着檀香味——那是南洋商船才带来的香料。父亲留下的寒铁匕首断成两截，
断口上有新锉痕。外账管事苏明远袖口也沾着同样的檀香。
"""
