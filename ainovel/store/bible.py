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
import shutil
import sys
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..errors import BibleDegradedError, ProjectError

_MODULE = None

# 与 novel_generator/story_bible.py 的 _BIBLE_FILES 保持一致
BIBLE_FILES: Dict[str, str] = {
    "world": "world.json",
    "characters": "characters.json",
    "relations": "relations.json",
    "threads": "threads.json",
    "chapter_plan": "chapter_plan.json",
}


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


def _entry_counts(docs: Dict[str, Any]) -> Dict[str, int]:
    """各文件里「有效条目」的数量，用于防止空结构覆盖非空文件。"""
    world = docs.get("world") or {}
    return {
        "world": sum(len(world.get(key) or []) for key in
                     ("rules", "geography", "factions", "timeline", "taboos")),
        "characters": len((docs.get("characters") or {}).get("characters") or []),
        "relations": len((docs.get("relations") or {}).get("relations") or []),
        "threads": len((docs.get("threads") or {}).get("threads") or []),
        "chapter_plan": len((docs.get("chapter_plan") or {}).get("chapters") or []),
    }


def inspect_bible(project_dir: str) -> Dict[str, Any]:
    """逐文件检查：缺失允许；存在但解析失败/顶层不是对象记为 degraded。"""
    root = bible_dir(project_dir)
    health: Dict[str, Any] = {"degraded": False, "errors": [], "files": {}, "docs": {}}
    for key, filename in BIBLE_FILES.items():
        path = os.path.join(root, filename)
        info: Dict[str, Any] = {"path": path, "exists": os.path.exists(path),
                                "bytes": 0, "ok": True, "error": "", "entries": 0}
        if info["exists"]:
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    raw = handle.read()
                info["bytes"] = len(raw.encode("utf-8"))
                data = json.loads(raw) if raw.strip() else None
                if not isinstance(data, dict):
                    raise ValueError("顶层不是 JSON 对象")
                health["docs"][key] = data
                info["entries"] = _entry_counts({key: data})[key]
            except (OSError, json.JSONDecodeError, ValueError) as error:
                info["ok"] = False
                info["error"] = f"{type(error).__name__}: {error}"
                health["degraded"] = True
                health["errors"].append(f"{filename}：{info['error']}")
        health["files"][key] = info
    return health


def bible_health(project_dir: str) -> Dict[str, Any]:
    """供界面展示的设定库健康信息（不含正文文档）。"""
    health = inspect_bible(project_dir)
    health.pop("docs", None)
    return health


def backup_bible(project_dir: str) -> str:
    """把现有五份 JSON 复制到 story_bible/backup/<时间戳>/，返回备份目录。"""
    root = bible_dir(project_dir)
    existing = [name for name in BIBLE_FILES.values()
                if os.path.isfile(os.path.join(root, name))]
    if not existing:
        return ""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = os.path.join(root, "backup", stamp)
    suffix = 1
    while os.path.exists(target):
        suffix += 1
        target = os.path.join(root, "backup", f"{stamp}-{suffix}")
    os.makedirs(target, exist_ok=True)
    for name in existing:
        shutil.copy2(os.path.join(root, name), os.path.join(target, name))
    return target


def _last_good_dir(project_dir: str) -> str:
    return os.path.join(bible_dir(project_dir), "backup", "last-good")


def snapshot_last_good(project_dir: str) -> str:
    """保存成功后留一份最近可用快照；文件已损坏时跳过，避免覆盖好快照。"""
    health = inspect_bible(project_dir)
    if health["degraded"]:
        return ""
    existing = [name for key, name in BIBLE_FILES.items()
                if health["files"][key]["exists"]]
    if not existing:
        return ""
    target = _last_good_dir(project_dir)
    os.makedirs(target, exist_ok=True)
    for name in existing:
        shutil.copy2(os.path.join(bible_dir(project_dir), name),
                     os.path.join(target, name))
    return target


def restore_last_good(project_dir: str) -> str:
    """把最近一次可用快照复制回 story_bible，返回来源目录。"""
    source = _last_good_dir(project_dir)
    if not os.path.isdir(source) or not os.listdir(source):
        raise BibleDegradedError("没有可恢复的设定库快照（story_bible/backup/last-good 不存在）")
    root = bible_dir(project_dir)
    os.makedirs(root, exist_ok=True)
    for name in BIBLE_FILES.values():
        origin = os.path.join(source, name)
        if os.path.isfile(origin):
            shutil.copy2(origin, os.path.join(root, name))
    return source


def load_bible_docs(project_dir: str, *, strict: bool = True) -> Dict[str, Any]:
    """读取五份 JSON；损坏时默认抛错，绝不把空结构当成正常数据返回。"""
    health = inspect_bible(project_dir)
    if health["degraded"] and strict:
        raise BibleDegradedError(
            "设定库读取失败：" + "；".join(health["errors"]),
            paths=[item["path"] for item in health["files"].values() if not item["ok"]],
        )
    return _sb().load_bible(project_dir)


def save_bible_docs(project_dir: str, docs: Dict[str, Any], *,
                    allow_shrink: bool = False) -> None:
    """保存前比对磁盘：损坏或空结构覆盖非空文件时拒绝写入，并先备份。"""
    health = inspect_bible(project_dir)
    paths = [item["path"] for item in health["files"].values()]
    if health["degraded"]:
        backup = backup_bible(project_dir)
        hint = "可用 story_bible/backup/last-good 恢复" if os.path.isdir(_last_good_dir(project_dir)) else ""
        raise BibleDegradedError(
            "设定库文件损坏，已拒绝写回以防丢数据：" + "；".join(health["errors"])
            + (f"（{hint}）" if hint else ""),
            paths=[item["path"] for item in health["files"].values() if not item["ok"]],
            backup_dir=backup,
        )
    old_counts = _entry_counts(health["docs"])
    new_counts = _entry_counts(docs)
    shrunk = [key for key, old in old_counts.items() if old > 0 and new_counts[key] == 0]
    if shrunk and not allow_shrink:
        backup = backup_bible(project_dir)
        detail = "、".join(f"{key} {old_counts[key]}→0" for key in shrunk)
        raise BibleDegradedError(
            f"内存中的设定库为空而磁盘上仍有数据（{detail}），已拒绝覆盖",
            paths=paths, backup_dir=backup,
        )
    _sb().save_bible(project_dir, docs)
    snapshot_last_good(project_dir)


def project_state(project_dir: str, chapter: Optional[int] = None) -> Dict[str, Any]:
    """截至第 N 章的投影（None 表示全部增量）。"""
    return _sb().project_at_chapter(project_dir, chapter)


def append_delta(project_dir: str, delta: Dict[str, Any], overwrite: bool = False) -> str:
    return _sb().append_delta(project_dir, delta, overwrite=overwrite)


def apply_delta_to_docs(docs: Dict[str, Any], delta: Dict[str, Any]) -> Dict[str, int]:
    """把增量应用到设定库文件结构（v0.7.2）。

    - state_changes 写进 characters.json 并追加 state_history；
    - threads 的 advance/payoff 写进 threads.json 的 status 与 history；
    投影层对同一章同一字段做了幂等保护，不会重复记 history。
    """
    chapter = int(delta.get("chapter") or 0)
    stats = {"state_changes": 0, "threads_opened": 0, "threads_advanced": 0, "threads_closed": 0}
    characters = docs.setdefault("characters", {}).setdefault("characters", [])
    char_by_id = {str(char.get("id")): char for char in characters if isinstance(char, dict)}
    for change in delta.get("state_changes") or []:
        if not isinstance(change, dict):
            continue
        char = char_by_id.get(str(change.get("char") or ""))
        field_name = str(change.get("field") or "")
        if char is None or not field_name:
            continue
        old_value = char.get(field_name)
        char[field_name] = change.get("to")
        history = char.setdefault("state_history", [])
        if not any(item.get("chapter") == chapter and item.get("field") == field_name
                   for item in history if isinstance(item, dict)):
            history.append({
                "chapter": chapter,
                "field": field_name,
                "from": old_value,
                "to": change.get("to"),
                "cause": change.get("cause", ""),
                "evidence": change.get("evidence", ""),
            })
        stats["state_changes"] += 1

    threads = docs.setdefault("threads", {}).setdefault("threads", [])
    thread_by_id = {str(item.get("id")): item for item in threads if isinstance(item, dict)}
    operations = delta.get("threads") or {}
    for item in operations.get("opened") or []:
        if isinstance(item, str):
            item = {"id": item, "title": item}
        if not isinstance(item, dict) or not item.get("id"):
            continue
        thread_id = str(item["id"])
        if thread_id in thread_by_id:
            continue
        thread = {
            "id": thread_id,
            "kind": item.get("kind", "foreshadow"),
            "title": item.get("title", ""),
            "detail": item.get("detail", ""),
            "setup_chapter": chapter,
            "due": item.get("due", [None, None]),
            "status": "open",
            "payoff_chapter": None,
            "history": [],
        }
        threads.append(thread)
        thread_by_id[thread_id] = thread
        stats["threads_opened"] += 1
    for key, stat_key in (("advanced", "threads_advanced"), ("closed", "threads_closed")):
        for item in operations.get(key) or []:
            thread_id = str((item.get("id") if isinstance(item, dict) else item) or "")
            thread = thread_by_id.get(thread_id)
            if thread is None:
                continue
            history = thread.setdefault("history", [])
            already = any(row.get("chapter") == chapter and row.get("change") == key
                          for row in history if isinstance(row, dict))
            if key == "advanced":
                if thread.get("status") == "open":
                    thread["status"] = "advanced"
            else:
                thread["status"] = "paid"
                thread["payoff_chapter"] = (item.get("payoff_chapter")
                                            if isinstance(item, dict) else None) or chapter
            if not already:
                history.append({
                    "chapter": chapter,
                    "change": key,
                    "evidence": (item.get("evidence") if isinstance(item, dict) else "") or "",
                })
            stats[stat_key] += 1
    return stats


def apply_delta_to_bible(project_dir: str, delta: Dict[str, Any]) -> Dict[str, int]:
    """把增量应用回 story_bible/*.json（失败由调用方降级，不影响终稿）。"""
    docs = load_bible_docs(project_dir)
    stats = apply_delta_to_docs(docs, delta)
    save_bible_docs(project_dir, docs)
    return stats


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
    snapshot_last_good(project_dir)
    return True


def canonical_delta(delta: Dict[str, Any]) -> str:
    """比较 delta 内容时忽略时间戳等易变字段。"""
    payload = {k: v for k, v in (delta or {}).items() if k not in ("created_at", "schema_version")}
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)
