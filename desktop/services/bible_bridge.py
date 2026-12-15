# desktop/services/bible_bridge.py
# -*- coding: utf-8 -*-
"""设定库桥：读四类账本、保存单条并校验。

写入顺序固定为「先内存校验，ERROR 不落盘；再 save_bible；最后整库复检」，
避免界面编辑把 story_bible 写坏。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from ainovel.store import bible

CATEGORIES: Dict[str, Dict[str, str]] = {
    "characters": {"label": "人物", "container": "characters"},
    "relations": {"label": "关系", "container": "relations"},
    "rules": {"label": "世界观规则", "container": "rules"},
    "threads": {"label": "伏笔", "container": "threads"},
}


def _entries(docs: Dict[str, Any], category: str) -> List[Dict[str, Any]]:
    if category == "characters":
        return docs["characters"].setdefault("characters", [])
    if category == "relations":
        return docs["relations"].setdefault("relations", [])
    if category == "rules":
        return docs["world"].setdefault("rules", [])
    if category == "threads":
        return docs["threads"].setdefault("threads", [])
    raise ValueError(f"未知设定分类：{category}")


def _label(category: str, item: Dict[str, Any]) -> str:
    if category == "characters":
        return (f"{item.get('name') or '未命名'}　[{item.get('status') or 'unknown'}]"
                f"　最后出场：{item.get('last_seen_chapter') or '—'}")
    if category == "relations":
        return (f"{item.get('from') or '?'} → {item.get('to') or '?'}"
                f"　[{item.get('type') or '?'}]　变更历史 {len(item.get('history') or [])} 条")
    if category == "rules":
        text = str(item.get("statement") or "")[:36]
        return f"{item.get('id') or '—'}　[{item.get('type') or '?'}]　{text}"
    return (f"{item.get('id') or '—'}　{item.get('title') or '未命名'}　"
            f"[{item.get('status') or '?'}]")


def load_category(project_dir: str, category: str) -> List[Dict[str, Any]]:
    docs = bible.load_bible_docs(project_dir)
    return [dict(item) for item in _entries(docs, category) if isinstance(item, dict)]


def load_overview(project_dir: str) -> Dict[str, Any]:
    """列表 + 投影（人物当前状态 / 关系历史），供页面一次刷新。"""
    docs = bible.load_bible_docs(project_dir)
    try:
        projection = bible.project_state(project_dir, None)
    except Exception:
        projection = {}
    projected_chars = projection.get("characters") or {}
    rows: Dict[str, List[Dict[str, Any]]] = {}
    for category in CATEGORIES:
        items = []
        for index, item in enumerate(_entries(docs, category)):
            if not isinstance(item, dict):
                continue
            row = {
                "index": index,
                "id": item.get("id") or "",
                "label": _label(category, item),
                "payload": dict(item),
            }
            if category == "characters":
                current = projected_chars.get(item.get("id")) or {}
                row["status"] = current.get("status") or item.get("status")
                row["last_seen_chapter"] = current.get("last_seen_chapter") or item.get("last_seen_chapter")
                row["state_history"] = current.get("state_history") or []
                row["label"] = (f"{item.get('name') or '未命名'}　[{row['status'] or 'unknown'}]"
                                f"　最后出场：{row['last_seen_chapter'] or '—'}")
            if category == "relations":
                row["history"] = item.get("history") or []
            items.append(row)
        rows[category] = items
    return {
        "categories": rows,
        "validation": bible.validate_bible(project_dir),
        "counts": {category: len(items) for category, items in rows.items()},
        "health": bible.bible_health(project_dir),
    }


def save_entry(project_dir: str, category: str, index: int,
               payload: Dict[str, Any]) -> Tuple[bool, Dict[str, Any]]:
    """保存单条；返回 (是否落盘, 结果含 issues/summary)。"""
    if category not in CATEGORIES:
        raise ValueError(f"未知设定分类：{category}")
    if not isinstance(payload, dict):
        raise ValueError("条目必须是 JSON 对象")
    docs = bible.load_bible_docs(project_dir)
    entries = _entries(docs, category)
    if index < 0 or index >= len(entries):
        if index != -1:
            raise ValueError(f"条目下标越界：{index} / {len(entries)}")
        entries.append(payload)
    else:
        entries[index] = payload
    pre_issues = bible.validate_bible_docs(docs)
    errors = [item for item in pre_issues if item.get("level") == "ERROR"]
    if errors:
        return False, {"issues": pre_issues, "errors": errors, "saved": False}
    bible.save_bible_docs(project_dir, docs)
    issues = bible.validate_bible(project_dir)
    summary = {"ERROR": 0, "WARN": 0, "INFO": 0}
    for item in issues:
        summary[item.get("level", "INFO")] = summary.get(item.get("level", "INFO"), 0) + 1
    return True, {"issues": issues, "summary": summary, "saved": True}


def delete_entry(project_dir: str, category: str, index: int) -> bool:
    """删除单条（先校验再落盘，供页面右键/按钮使用）。"""
    if category not in CATEGORIES:
        return False
    docs = bible.load_bible_docs(project_dir)
    entries = _entries(docs, category)
    if not (0 <= index < len(entries)):
        return False
    entries.pop(index)
    if any(item.get("level") == "ERROR" for item in bible.validate_bible_docs(docs)):
        return False
    bible.save_bible_docs(project_dir, docs, allow_shrink=True)
    return True
