# ainovel/store/summaries.py
# -*- coding: utf-8 -*-
"""分级摘要：L0（每章）→ L1（每 5 章）→ L2（每 10 章）→ L3（每卷）。

字段约定（v0.2）：
- L1/L2/L3 都带 `range`、`chapters`、`summary`、`events`、`open_threads`、
  `state_delta`、`revision`、`stale`、`created_at`、`updated_at`；
- L1 由最近 5 条 L0 合并；L2 由两条 L1 + L0 明细合并；L3 由该卷内所有 L2/L1 合并；
- 合并全部是确定性结构压缩（不调模型），保证离线可复现、不丢线索；
- 失效规则：重写某章后，覆盖该章的 L1/L2/L3 先被标记 `stale`，
  再按「块内章节齐全」决定是否立即重算；不齐全则保留 stale 标记等后续补齐。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..util import atomic_write_json, now_iso, read_json
from .project import ProjectStore

L1_SPAN = 5
L2_SPAN = 10


# --------------------------------------------------------------------------- L0


def write_l0(store: ProjectStore, chapter: int, payload: Dict[str, Any], *, overwrite: bool = False) -> str:
    path = store.paths.l0_json(chapter)
    if not overwrite:
        existing = read_json(path, None)
        if isinstance(existing, dict):
            return path
    revision = 1
    existing = read_json(path, None)
    if isinstance(existing, dict):
        revision = int(existing.get("revision") or 1) + 1
    doc = {
        "level": "L0",
        "chapter": chapter,
        "created_at": (existing or {}).get("created_at") or now_iso(),
        "updated_at": now_iso(),
        "revision": revision,
        "summary": payload.get("summary", ""),
        "events": payload.get("events", []),
        "state_delta": payload.get("state_delta", []),
        "open_threads": payload.get("open_threads", []),
        "style_notes": payload.get("style_notes", ""),
        "source": payload.get("source") or "llm",
    }
    atomic_write_json(path, doc)
    return path


def read_l0(store: ProjectStore, chapter: int) -> Optional[Dict[str, Any]]:
    data = read_json(store.paths.l0_json(chapter), None)
    return data if isinstance(data, dict) else None


# --------------------------------------------------------------------------- 工具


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


def _merge_state_delta(summaries: List[Dict[str, Any]], limit: int = 40) -> List[Dict[str, Any]]:
    merged: List[Dict[str, Any]] = []
    for summary in summaries:
        for change in summary.get("state_delta") or []:
            if isinstance(change, dict):
                merged.append(change)
    return merged[-limit:]


def _body(events: List[Dict[str, Any]]) -> str:
    return "；".join(
        str(e.get("summary") or e.get("title") or "").strip()
        for e in events
        if isinstance(e, dict) and (e.get("summary") or e.get("title"))
    )


def _l1_range_for(chapter: int) -> tuple:
    start = ((max(1, chapter) - 1) // L1_SPAN) * L1_SPAN + 1
    return start, start + L1_SPAN - 1


def _l2_range_for(chapter: int) -> tuple:
    start = ((max(1, chapter) - 1) // L2_SPAN) * L2_SPAN + 1
    return start, start + L2_SPAN - 1


def _max_committed(store: ProjectStore) -> int:
    import os
    import re

    highest = 0
    if os.path.isdir(store.paths.chapters_dir):
        for name in os.listdir(store.paths.chapters_dir):
            match = re.match(r"^(\d{4})\.md$", name)
            if match:
                highest = max(highest, int(match.group(1)))
    return highest


def _l0_range(store: ProjectStore, start: int, end: int) -> List[Dict[str, Any]]:
    return [doc for doc in (read_l0(store, ch) for ch in range(start, end + 1)) if doc]


# --------------------------------------------------------------------------- L1


def read_l1(store: ProjectStore, chapter: int) -> Optional[Dict[str, Any]]:
    """取覆盖该章的五章块摘要。"""
    start, end = _l1_range_for(chapter)
    data = read_json(store.paths.l1_json(start, end), None)
    return data if isinstance(data, dict) else None


def write_l1(store: ProjectStore, start: int, end: int, *, overwrite: bool = False) -> Optional[str]:
    path = store.paths.l1_json(start, end)
    existing = read_json(path, None)
    if isinstance(existing, dict) and not overwrite:
        return path
    summaries = _l0_range(store, start, end)
    if not summaries:
        return None
    events = _merge_events(summaries)
    open_threads = _merge_threads(summaries)
    body = _body(events)
    doc = {
        "level": "L1",
        "range": [start, end],
        "chapters": [int(s.get("chapter") or 0) for s in summaries],
        "created_at": (existing or {}).get("created_at") or now_iso(),
        "updated_at": now_iso(),
        "revision": int((existing or {}).get("revision") or 0) + 1,
        "summary": (f"第{start}–{end}章：" + body[:600]) if body else f"第{start}–{end}章摘要缺失",
        "events": events,
        "open_threads": open_threads,
        "state_delta": _merge_state_delta(summaries),
        "merge_mode": "deterministic",
        "stale": False,
    }
    atomic_write_json(path, doc)
    return path


def write_l1_if_needed(store: ProjectStore, chapter: int, *, overwrite: bool = False) -> Optional[str]:
    """第 5/10/15… 章触发：把最近 5 个 L0 确定性合并成 L1。"""
    if chapter % L1_SPAN != 0:
        return None
    return write_l1(store, chapter - L1_SPAN + 1, chapter, overwrite=overwrite)


# --------------------------------------------------------------------------- L2


def read_l2(store: ProjectStore, chapter: int) -> Optional[Dict[str, Any]]:
    start, end = _l2_range_for(chapter)
    data = read_json(store.paths.l2_json(start, end), None)
    return data if isinstance(data, dict) else None


def write_l2(store: ProjectStore, start: int, end: int, *, overwrite: bool = False) -> Optional[str]:
    path = store.paths.l2_json(start, end)
    existing = read_json(path, None)
    if isinstance(existing, dict) and not overwrite:
        return path
    l1_blocks: List[Dict[str, Any]] = []
    for block_start in range(start, end + 1, L1_SPAN):
        block_end = min(block_start + L1_SPAN - 1, end)
        block = read_json(store.paths.l1_json(block_start, block_end), None)
        if isinstance(block, dict):
            l1_blocks.append(block)
    summaries = l1_blocks or _l0_range(store, start, end)
    if not summaries:
        return None
    events = _merge_events(summaries)
    open_threads = _merge_threads(summaries)
    body = _body(events)
    doc = {
        "level": "L2",
        "range": [start, end],
        "chapters": [ch for ch in range(start, end + 1)
                     if read_json(store.paths.l0_json(ch), None)],
        "created_at": (existing or {}).get("created_at") or now_iso(),
        "updated_at": now_iso(),
        "revision": int((existing or {}).get("revision") or 0) + 1,
        "summary": (f"第{start}–{end}章：" + body[:800]) if body else f"第{start}–{end}章摘要缺失",
        "events": events,
        "open_threads": open_threads,
        "state_delta": _merge_state_delta(summaries),
        "blocks_l1": [{"range": b.get("range"), "summary": b.get("summary"),
                       "open_threads": b.get("open_threads") or []} for b in l1_blocks],
        "merge_mode": "deterministic",
        "stale": False,
    }
    atomic_write_json(path, doc)
    return path


def write_l2_if_needed(store: ProjectStore, chapter: int, *, overwrite: bool = False) -> Optional[str]:
    """第 10/20/30… 章触发 L2；只合并已存在的 L1/L0。"""
    if chapter % L2_SPAN != 0:
        return None
    return write_l2(store, chapter - L2_SPAN + 1, chapter, overwrite=overwrite)


# --------------------------------------------------------------------------- L3


def volume_for_chapter(volumes: Dict[str, Any], chapter: int) -> Optional[Dict[str, Any]]:
    for volume in (volumes or {}).get("volumes") or []:
        rng = volume.get("chapter_range") or []
        if len(rng) == 2 and rng[0] is not None and rng[1] is not None:
            if int(rng[0]) <= chapter <= int(rng[1]):
                return volume
    return None


def read_l3(store: ProjectStore, chapter: int,
            volumes: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    volumes = volumes if volumes is not None else store.outline_volumes()
    volume = volume_for_chapter(volumes, chapter)
    if not volume:
        return None
    data = read_json(store.paths.l3_json(str(volume.get("id") or "V1")), None)
    return data if isinstance(data, dict) else None


def write_l3(store: ProjectStore, volume: Dict[str, Any], *, start: int, end: int,
             overwrite: bool = False) -> Optional[str]:
    volume_id = str(volume.get("id") or "V1")
    path = store.paths.l3_json(volume_id)
    existing = read_json(path, None)
    if isinstance(existing, dict) and not overwrite:
        return path
    l2_blocks: List[Dict[str, Any]] = []
    for block_start in range(start, end + 1, L2_SPAN):
        block_end = min(block_start + L2_SPAN - 1, end)
        block = read_json(store.paths.l2_json(block_start, block_end), None)
        if isinstance(block, dict):
            l2_blocks.append(block)
    summaries = l2_blocks or _l0_range(store, start, end)
    if not summaries:
        return None
    events = _merge_events(summaries)
    open_threads = _merge_threads(summaries)
    body = _body(events)
    doc = {
        "level": "L3",
        "volume": {"id": volume_id, "title": volume.get("title") or "",
                   "goal": volume.get("goal") or ""},
        "range": [start, end],
        "chapters": [ch for ch in range(start, end + 1)
                     if read_json(store.paths.l0_json(ch), None)],
        "created_at": (existing or {}).get("created_at") or now_iso(),
        "updated_at": now_iso(),
        "revision": int((existing or {}).get("revision") or 0) + 1,
        "summary": (f"{volume.get('title') or volume_id}（第{start}–{end}章）：" + body[:1000])
        if body else f"第{start}–{end}章卷摘要缺失",
        "events": events,
        "open_threads": open_threads,
        "state_delta": _merge_state_delta(summaries),
        "blocks_l2": [{"range": b.get("range"), "summary": b.get("summary")} for b in l2_blocks],
        "merge_mode": "deterministic",
        "stale": False,
    }
    atomic_write_json(path, doc)
    return path


def write_l3_if_needed(store: ProjectStore, chapter: int, *, volumes: Optional[Dict[str, Any]] = None,
                       overwrite: bool = False) -> Optional[str]:
    volumes = volumes if volumes is not None else store.outline_volumes()
    volume = volume_for_chapter(volumes, chapter)
    if not volume:
        return None
    rng = volume.get("chapter_range") or [1, chapter]
    if int(rng[1]) != int(chapter):
        return None  # 只在卷末章触发
    return write_l3(store, volume, start=int(rng[0]), end=int(rng[1]), overwrite=overwrite)


# --------------------------------------------------------------------------- 失效与刷新


def _mark_file(path: str, reason: str) -> bool:
    data = read_json(path, None)
    if not isinstance(data, dict):
        return False
    data["stale"] = True
    data["stale_reason"] = reason
    data["stale_at"] = now_iso()
    atomic_write_json(path, data)
    return True


def mark_stale(store: ProjectStore, chapter: int,
               volumes: Optional[Dict[str, Any]] = None) -> List[str]:
    """把覆盖该章的 L1/L2/L3 标记为 stale（不删除内容）。"""
    marked: List[str] = []
    l1_start, l1_end = _l1_range_for(chapter)
    l1_path = store.paths.l1_json(l1_start, l1_end)
    if _mark_file(l1_path, f"chapter_{chapter}_rewritten"):
        marked.append(l1_path)

    l2_start, l2_end = _l2_range_for(chapter)
    l2_path = store.paths.l2_json(l2_start, l2_end)
    if _mark_file(l2_path, f"chapter_{chapter}_rewritten"):
        marked.append(l2_path)

    volumes = volumes if volumes is not None else store.outline_volumes()
    volume = volume_for_chapter(volumes, chapter)
    if volume:
        l3_path = store.paths.l3_json(str(volume.get("id") or "V1"))
        if _mark_file(l3_path, f"chapter_{chapter}_rewritten"):
            marked.append(l3_path)
    return marked


def refresh_hierarchy(store: ProjectStore, chapter: int,
                      volumes: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """重写某章后的摘要刷新：先标 stale，再按块完整性决定重算。"""
    volumes = volumes if volumes is not None else store.outline_volumes()
    marked = mark_stale(store, chapter, volumes)
    highest = _max_committed(store)
    recomputed: List[str] = []

    l1_start, l1_end = _l1_range_for(chapter)
    if l1_end <= highest:
        path = write_l1(store, l1_start, l1_end, overwrite=True)
        if path:
            recomputed.append(path)

    l2_start, l2_end = _l2_range_for(chapter)
    if l2_end <= highest:
        path = write_l2(store, l2_start, l2_end, overwrite=True)
        if path:
            recomputed.append(path)

    volume = volume_for_chapter(volumes, chapter)
    if volume:
        rng = volume.get("chapter_range") or []
        if len(rng) == 2 and int(rng[1]) <= highest:
            path = write_l3(store, volume, start=int(rng[0]), end=int(rng[1]), overwrite=True)
            if path:
                recomputed.append(path)
    return {"chapter": chapter, "stale_marked": marked, "recomputed": recomputed}
