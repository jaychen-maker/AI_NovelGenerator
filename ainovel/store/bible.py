# ainovel/store/bible.py
# -*- coding: utf-8 -*-
"""设定库适配层：复用 novel_generator.story_bible 的结构与增量账本。

story_bible 的数据契约（由设定架构师维护）：
- characters / relations / threads / world / chapter_plan 五份 JSON；
- deltas/chapter_NNN.json 按章只追加，字段 events / state_changes /
  relation_changes / threads{opened,advanced,closed} / new_entities / world_claims；
- project_state() 用增量重放出「截至某章」的人物、关系、伏笔状态。

本模块只做适配，不复制 schema。
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from typing import Any, Dict, List, Optional

from ..errors import ProjectError

_MODULE = None


def _repo_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _load_story_bible():
    """直接按文件路径加载 story_bible，避免触发 novel_generator/__init__ 的 GUI 依赖。"""
    path = os.path.join(_repo_root(), "novel_generator", "story_bible.py")
    if not os.path.isfile(path):
        raise ProjectError(
            "找不到 novel_generator/story_bible.py；请确认已应用 story_bible 补丁且仓库完整"
        )
    spec = importlib.util.spec_from_file_location("_ainovel_story_bible", path)
    if spec is None or spec.loader is None:  # pragma: no cover
        raise ProjectError("无法加载 novel_generator/story_bible.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("_ainovel_story_bible", module)
    spec.loader.exec_module(module)
    return module


def _sb():
    global _MODULE
    if _MODULE is not None:
        return _MODULE
    _MODULE = _load_story_bible()
    return _MODULE


def bible_dir(project_dir: str) -> str:
    return os.path.join(project_dir, "story_bible")


def bible_exists(project_dir: str) -> bool:
    return _sb().bible_exists(project_dir)


def load_bible_docs(project_dir: str) -> Dict[str, Any]:
    return _sb().load_bible(project_dir)


def save_bible_docs(project_dir: str, docs: Dict[str, Any]) -> None:
    _sb().save_bible(project_dir, docs)


def project_state(project_dir: str, chapter: Optional[int] = None) -> Dict[str, Any]:
    """截至第 N 章的投影（None 表示全部增量）。"""
    return _sb().project_at_chapter(project_dir, chapter)


def append_delta(project_dir: str, delta: Dict[str, Any], overwrite: bool = False) -> str:
    return _sb().append_delta(project_dir, delta, overwrite=overwrite)


def validate_delta(delta: Dict[str, Any]) -> List[Dict[str, str]]:
    return _sb().validate_delta(delta)


def load_deltas(project_dir: str, up_to_chapter: Optional[int] = None) -> List[Dict[str, Any]]:
    return _sb().load_deltas(project_dir, up_to_chapter)


def delta_path(project_dir: str, chapter: int) -> str:
    return _sb().delta_path(project_dir, chapter)


def validate_bible(project_dir: str) -> List[Dict[str, str]]:
    return _sb().validate_bible(load_bible_docs(project_dir))


def validate_bible_docs(docs: Dict[str, Any]) -> List[Dict[str, str]]:
    """保存前校验内存中的设定库，避免把坏结构写回盘。"""
    return _sb().validate_bible(docs)


# --------------------------------------------------------------------------- 构造器


def make_character(
    char_id: str,
    name: str,
    *,
    aliases: Optional[List[str]] = None,
    status: str = "alive",
    location: str = "",
    description: str = "",
    body_state: str = "",
    psychology: str = "",
    role: str = "",
    inventory: Optional[List[Dict[str, Any]]] = None,
    abilities: Optional[List[Dict[str, Any]]] = None,
    first_chapter: Optional[int] = None,
) -> Dict[str, Any]:
    return {
        "id": char_id,
        "name": name,
        "aliases": list(aliases or []),
        "role": role,
        "status": status,
        "location": location,
        "first_chapter": first_chapter,
        "last_seen_chapter": first_chapter,
        "arc_stage": "",
        "description": description,
        "body_state": body_state,
        "psychology": psychology,
        "inventory": list(inventory or []),
        "abilities": list(abilities or []),
        "secrets": [],
        "events": [],
        "notes": [],
        "state_history": [],
        "source": "ainovel/init",
    }


def make_item(name: str, *, state: str = "normal", description: str = "", since_chapter: Optional[int] = None) -> Dict[str, Any]:
    return {"item": name, "description": description, "state": state, "since_chapter": since_chapter}


def make_rule(
    rule_id: str,
    statement: str,
    *,
    rule_type: str = "法则",
    hard: bool = True,
    scope: str = "global",
) -> Dict[str, Any]:
    return {
        "id": rule_id,
        "type": rule_type,
        "statement": statement,
        "scope": scope,
        "immutable": False,
        "hard": hard,
        "since_chapter": None,
        "source_chapter": None,
        "status": "canon",
        "tags": [],
        "evidence": "",
    }


def make_thread(
    thread_id: str,
    title: str,
    *,
    detail: str = "",
    kind: str = "foreshadow",
    setup_chapter: Optional[int] = None,
    due: Optional[List[Optional[int]]] = None,
    status: str = "open",
) -> Dict[str, Any]:
    return {
        "id": thread_id,
        "kind": kind,
        "title": title,
        "detail": detail,
        "act": "",
        "setup_chapter": setup_chapter,
        "due": list(due or [None, None]),
        "status": status,
        "payoff_chapter": None,
        "depends_on": [],
        "owner": None,
        "source_chapter": setup_chapter,
        "history": [],
        "source": "ainovel/init",
    }


def make_chapter_plan_entry(
    chapter: int,
    *,
    title: str = "",
    cast: Optional[List[str]] = None,
    location: str = "",
    story_day: Optional[int] = None,
    plant: Optional[List[str]] = None,
    advance: Optional[List[str]] = None,
    payoff: Optional[List[str]] = None,
    pov: str = "",
    notes: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    return {
        "chapter": chapter,
        "title": title,
        "cast": list(cast or []),
        "pov": pov,
        "location": location,
        "story_day": story_day,
        "plant": list(plant or []),
        "advance": list(advance or []),
        "payoff": list(payoff or []),
        "must_not": [],
        "notes": dict(notes or {}),
        "source": "ainovel/init",
    }


def init_bible(
    project_dir: str,
    *,
    characters: List[Dict[str, Any]],
    world_rules: List[Dict[str, Any]],
    threads: List[Dict[str, Any]],
    chapter_plan: List[Dict[str, Any]],
    geography: Optional[List[Dict[str, Any]]] = None,
    overwrite: bool = False,
) -> bool:
    """初始化设定库。已存在时默认不覆盖（保护正在写的书）。"""
    if bible_exists(project_dir) and not overwrite:
        return False
    module = _sb()
    world = module._empty_world("ainovel/init")  # noqa: SLF001 - 复用同一 schema
    world["rules"] = world_rules
    world["geography"] = geography or []
    characters_doc = module._empty_characters("ainovel/init")  # noqa: SLF001
    characters_doc["characters"] = characters
    relations_doc = module._empty_relations("ainovel/init")  # noqa: SLF001
    threads_doc = module._empty_threads("ainovel/init")  # noqa: SLF001
    threads_doc["threads"] = threads
    plan_doc = module._empty_chapter_plan("ainovel/init")  # noqa: SLF001
    plan_doc["chapters"] = {str(entry["chapter"]): entry for entry in chapter_plan}
    module.save_bible(
        project_dir,
        {
            "world": world,
            "characters": characters_doc,
            "relations": relations_doc,
            "threads": threads_doc,
            "chapter_plan": plan_doc,
        },
    )
    return True


def canonical_delta(delta: Dict[str, Any]) -> str:
    """比较 delta 内容时忽略时间戳等易变字段。"""
    payload = {k: v for k, v in (delta or {}).items() if k not in ("created_at", "schema_version")}
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)
