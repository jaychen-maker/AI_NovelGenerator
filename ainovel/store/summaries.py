# ainovel/store/summaries.py
# -*- coding: utf-8 -*-
"""分级摘要的落盘与合并（v0.1 只做 L0 章摘要与 L1 五章块摘要）。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..util import atomic_write_json, now_iso, read_json
from .project import ProjectStore


def write_l0(store: ProjectStore, chapter: int, payload: Dict[str, Any], *, overwrite: bool = False) -> str:
    path = store.paths.l0_json(chapter)
    if not overwrite:
        existing = read_json(path, None)
        if isinstance(existing, dict):
            return path
    doc = {
        "level": "L0",
        "chapter": chapter,
        "created_at": now_iso(),
        "summary": payload.get("summary", ""),
        "events": payload.get("events", []),
        "state_delta": payload.get("state_delta", []),
        "open_threads": payload.get("open_threads", []),
        "style_notes": payload.get("style_notes", ""),
    }
    atomic_write_json(path, doc)
    return path


def read_l0(store: ProjectStore, chapter: int) -> Optional[Dict[str, Any]]:
    data = read_json(store.paths.l0_json(chapter), None)
    return data if isinstance(data, dict) else None


def read_l1(store: ProjectStore, chapter: int) -> Optional[Dict[str, Any]]:
    """取覆盖该章的五章块摘要。"""
    start = ((max(1, chapter) - 1) // 5) * 5 + 1
    end = start + 4
    data = read_json(store.paths.l1_json(start, end), None)
    return data if isinstance(data, dict) else None


def _merge_events(summaries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    for summary in summaries:
        for event in summary.get("events") or []:
            if isinstance(event, dict):
                events.append(event)
            elif isinstance(event, str) and event.strip():
                events.append({"summary": event.strip()})
    return events


def _merge_threads(summaries: List[Dict[str, Any]]) -> List[str]:
    open_threads: List[str] = []
    for summary in summaries:
        for thread in summary.get("open_threads") or []:
            text = thread if isinstance(thread, str) else str(thread)
            text = text.strip()
            if text and text not in open_threads:
                open_threads.append(text)
    return open_threads


def write_l1_if_needed(store: ProjectStore, chapter: int, *, overwrite: bool = False) -> Optional[str]:
    """第 5/10/15… 章触发：把最近 5 个 L0 确定性合并成 L1。

    合并是结构压缩，不调用模型：v0.1 保证「不丢线索」，散文质量留到后续版本用 summarizer 精修。
    """
    if chapter % 5 != 0:
        return None
    start, end = chapter - 4, chapter
    path = store.paths.l1_json(start, end)
    if not overwrite and read_json(path, None):
        return path
    summaries = [read_l0(store, ch) or {} for ch in range(start, end + 1)]
    summaries = [s for s in summaries if s]
    if not summaries:
        return None
    events = _merge_events(summaries)
    open_threads = _merge_threads(summaries)
    body = "；".join(
        str(e.get("summary") or e.get("title") or "").strip()
        for e in events
        if isinstance(e, dict) and (e.get("summary") or e.get("title"))
    )
    doc = {
        "level": "L1",
        "range": [start, end],
        "created_at": now_iso(),
        "summary": (f"第{start}–{end}章：" + body[:600]) if body else f"第{start}–{end}章摘要缺失",
        "events": events,
        "open_threads": open_threads,
        "chapters": [int(s.get("chapter") or 0) for s in summaries],
        "merge_mode": "deterministic",
    }
    atomic_write_json(path, doc)
    return path
