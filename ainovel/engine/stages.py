# ainovel/engine/stages.py
# -*- coding: utf-8 -*-
"""反向扩写六阶段（v0.1 最小实现）与项目初始化。

S0 输入 seed.md → S1 种子 → S2 梗概 → S3 人物 → S4 世界观 →
S5 分卷详纲 → S6 章表。

v0.1 的各阶段默认走确定性模板（离线、可复现），并保留 `router` 参数：
接上 architect 角色后即可改为模型生成（接口已就位）。
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from ..errors import ProjectError
from ..llm.roles import default_roles, default_style_profile, mock_roles
from ..store import bible
from ..store.project import DEFAULT_SETTINGS, ProjectStore, SCHEMA_VERSION
from ..util import atomic_write_json, ensure_dir, now_iso, read_text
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

_CHAPTER_TEMPLATES: List[Dict[str, Any]] = [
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
    slot = _CHAPTER_TEMPLATES[(index - 1) % len(_CHAPTER_TEMPLATES)]["slot"]
    return f"第{day}日 {slot}"


def _deterministic_seed(seed_text: str, genre: str) -> Dict[str, Any]:
    logline = (seed_text or "").strip().replace("\n", " ")[:200]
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


def _deterministic_premise(seed: Dict[str, Any], genre: str) -> Dict[str, Any]:
    premise = (
        "沈砚接手顾家账房后收到一封匿名威胁信，信纸带檀香味。他先怀疑外账管事苏明远，"
        "又发现父亲留下的寒铁匕首被人为折断、断口有新锉痕。阿棠欲言又止，宅中木箱来路不明。"
        "中段沈砚以查账为名试探苏明远，反被对方点破他在翻父亲的旧信，二人从暗斗转为明争；"
        "父亲之死从“急病”变成“灭口”，沈砚也第一次动手。终局他必须在交出账本换平安与"
        "揭开真相之间选择，而檀香味的来源会把他引向比苏明远更高的一层人。"
    )
    return {
        "schema_version": 1,
        "premise": premise,
        "themes": ["隐忍与爆发", "信任的价格", "父子之间未说完的话"],
        "compass": "终局方向：沈砚拿到完整檀香信并指认真凶，代价是失去顾宅；长线：檀香来源、断刃、阿棠的隐瞒。",
        "tone": "冷硬悬疑，克制的第三人称限知",
        "genre": genre,
        "created_at": now_iso(),
    }


def _deterministic_volumes(chapters: int) -> Dict[str, Any]:
    total = max(chapters, 12)
    return {
        "schema_version": 1,
        "volumes": [
            {
                "id": "V1",
                "title": "第一卷 檀香",
                "goal": "查清父亲死因，站稳账房的位置",
                "chapter_range": [1, total],
                "status": "detailed",
            }
        ],
        "created_at": now_iso(),
    }


def _deterministic_arcs(chapters: int) -> Dict[str, Any]:
    total = max(chapters, 12)
    return {
        "schema_version": 1,
        "arcs": [
            {
                "id": "A1",
                "volume_id": "V1",
                "goal": "从匿名信查到苏明远，再查到他背后的人",
                "chapter_range": [1, total],
                "status": "detailed",
            }
        ],
        "created_at": now_iso(),
    }


def _deterministic_chapters(chapters: int, words_per_chapter: int) -> List[Dict[str, Any]]:
    plans: List[Dict[str, Any]] = []
    for index in range(1, chapters + 1):
        template = _CHAPTER_TEMPLATES[(index - 1) % len(_CHAPTER_TEMPLATES)]
        repeat = (index - 1) // len(_CHAPTER_TEMPLATES)
        title = template["title"] if repeat == 0 else f"{template['title']}·{repeat + 1}"
        plans.append(
            {
                "chapter": index,
                "volume": 1,
                "arc": 1,
                "title": title,
                "goal": template["goal"],
                "conflict": template["conflict"],
                "turn": template["turn"],
                "hook": template["hook"],
                "emotion_curve": ["压抑", "紧绷", "决断"],
                "pov": "C-001",
                "characters_involved": template["characters_involved"],
                "key_items": template["key_items"],
                "location": template["location"],
                "story_time": _story_time(index),
                "word_target": words_per_chapter,
                "foreshadow_ops": [{"id": "T-001", "op": "plant" if index == 1 else "advance"}],
                "hook_type": "物件",
                "status": "planned",
            }
        )
    return plans


# --------------------------------------------------------------------------- 入口


def _write_stage(store: ProjectStore, name: str, payload: Dict[str, Any]) -> str:
    path = os.path.join(store.paths.outline_dir, name)
    atomic_write_json(path, payload)
    return path


def run_stage(store: ProjectStore, stage: str, *, chapters: int = 3,
              words_per_chapter: int = 1200, genre: str = "悬疑",
              router: Any = None, force: bool = False) -> Dict[str, Any]:
    """执行一个反向扩写阶段；已存在产物时默认复用（可 force 重算）。"""
    if stage not in STAGES:
        raise ProjectError(f"未知阶段：{stage}；可选：{', '.join(STAGES)}")
    store.ensure_layout()
    seed_text = store.seed_text()

    if stage == "seed":
        path = os.path.join(store.paths.outline_dir, "seed.json")
        if os.path.exists(path) and not force:
            return {"stage": stage, "path": path, "reused": True}
        payload = _deterministic_seed(seed_text, genre)
        return {"stage": stage, "path": _write_stage(store, "seed.json", payload), "reused": False}

    if stage == "premise":
        path = os.path.join(store.paths.outline_dir, "premise.json")
        if os.path.exists(path) and not force:
            return {"stage": stage, "path": path, "reused": True}
        seed = store.outline_seed() or _deterministic_seed(seed_text, genre)
        payload = _deterministic_premise(seed, genre)
        return {"stage": stage, "path": _write_stage(store, "premise.json", payload), "reused": False}

    if stage == "cast":
        docs = bible.load_bible_docs(store.root) if bible.bible_exists(store.root) else None
        if docs and docs["characters"].get("characters"):
            return {"stage": stage, "reused": True, "characters": len(docs["characters"]["characters"])}
        characters = [
            bible.make_character(
                item["id"],
                item["name"],
                aliases=item.get("aliases"),
                status=item.get("status", "alive"),
                location=item.get("location", ""),
                description=item.get("description", ""),
                body_state=item.get("body_state", ""),
                psychology=item.get("psychology", ""),
                role=item.get("role", ""),
                inventory=item.get("inventory"),
                first_chapter=1,
            )
            for item in DEMO_CAST
        ]
        _ensure_bible(store, characters=characters, rules=[], threads=[], plan=[], merge=True)
        return {"stage": stage, "reused": False, "characters": len(characters)}

    if stage == "world":
        docs = bible.load_bible_docs(store.root) if bible.bible_exists(store.root) else None
        if docs and docs["world"].get("rules"):
            return {"stage": stage, "reused": True, "rules": len(docs["world"]["rules"])}
        rules = [bible.make_rule(rid, statement, rule_type=rule_type, hard=True)
                 for rid, statement, rule_type in DEMO_RULES]
        geography = [
            {"id": "W-G001", "name": "青石巷顾宅", "description": "两进院落，前院账房，后院柴房与厨房。",
             "distance_days": {}, "source_chapter": None},
            {"id": "W-G002", "name": "城外义庄", "description": "停灵之处，沈崇的棺木停在这里。",
             "distance_days": {}, "source_chapter": None},
        ]
        _ensure_bible(store, characters=[], rules=rules, threads=[], plan=[], geography=geography, merge=True)
        return {"stage": stage, "reused": False, "rules": len(rules)}

    if stage == "volume_outline":
        volumes_path = os.path.join(store.paths.outline_dir, "volumes.json")
        arcs_path = os.path.join(store.paths.outline_dir, "arcs.json")
        if os.path.exists(volumes_path) and os.path.exists(arcs_path) and not force:
            return {"stage": stage, "reused": True}
        _write_stage(store, "volumes.json", _deterministic_volumes(chapters))
        _write_stage(store, "arcs.json", _deterministic_arcs(chapters))
        return {"stage": stage, "reused": False}

    # chapter_table
    if store.paths.chapters_json and os.path.exists(store.paths.chapters_json) and not force:
        return {"stage": stage, "reused": True, "chapters": len(store.chapter_plans())}
    plans = _deterministic_chapters(chapters, words_per_chapter)
    store.save_outline(plans, meta={"volume": 1, "arc": 1, "generated_by": "ainovel/stages"})
    name_to_id = {char["name"]: char["id"] for char in DEMO_CAST}
    _ensure_bible(
        store,
        characters=[],
        rules=[],
        threads=[bible.make_thread(t["id"], t["title"], detail=t["detail"], setup_chapter=t["setup_chapter"],
                                   due=t["due"]) for t in DEMO_THREADS],
        plan=[
            bible.make_chapter_plan_entry(
                p["chapter"], title=p["title"],
                cast=[name_to_id.get(name, name) for name in p["characters_involved"]],
                location=p["location"], story_day=None, plant=[],
                notes={"goal": p["goal"], "conflict": p["conflict"],
                       "turn": p["turn"], "hook": p["hook"]},
            )
            for p in plans
        ],
        merge=True,
    )
    return {"stage": stage, "reused": False, "chapters": len(plans)}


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
) -> Dict[str, Any]:
    """初始化项目：目录、project.json、角色链、文风档案、S1–S6 与设定库。"""
    store = ProjectStore(project_dir)
    if store.exists() and not force:
        raise ProjectError(f"{store.root} 已存在项目（project.json）；如需重建请显式 force")
    store.ensure_layout()

    settings = dict(DEFAULT_SETTINGS)
    settings.update(
        {
            "word_target": words_per_chapter,
            "context_window": 32768 if provider == "mock" else 65536,
            "reserved_output": 4096,
        }
    )
    project = {
        "schema_version": SCHEMA_VERSION,
        "engine_mode": "v2",
        "created_at": now_iso(),
        "title": _derive_title(seed_text),
        "genre": genre,
        "provider": provider,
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
            f.write(DEFAULT_SEED.strip() + "\n")

    roles = mock_roles("mock-writer") if provider == "mock" else default_roles()
    atomic_write_json(store.paths.roles_json, roles)
    atomic_write_json(store.paths.style_json, default_style_profile())
    atomic_write_json(os.path.join(store.paths.index_dir, "meta.json"), index_meta(store))

    results = []
    for stage in STAGES:
        results.append(
            run_stage(store, stage, chapters=chapters, words_per_chapter=words_per_chapter, genre=genre)
        )
    return {"project_dir": store.root, "settings": settings, "stages": results}


def _derive_title(seed_text: str) -> str:
    first = (seed_text or "").strip().splitlines()
    line = first[0].strip().lstrip("#").strip() if first else ""
    return line[:24] or "未命名长篇"


DEFAULT_SEED = """# 檀香

账房沈砚在父亲死后接手顾家账目。第一日黄昏，他在书房发现一封匿名信，
信纸带着檀香味——那是南洋商船才带来的香料。父亲留下的寒铁匕首断成两截，
断口上有新锉痕。外账管事苏明远袖口也沾着同样的檀香。
"""
