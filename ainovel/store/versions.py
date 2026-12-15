# ainovel/store/versions.py
# -*- coding: utf-8 -*-
"""章节版本历史：草稿 / 终稿 / 修订 / 分支。

布局（全部在项目目录内，不碰 chapters/ 与 drafts/ 现有文件）：

    versions/NNNN/0001.json
    versions/NNNN/0002.json ...

每条版本记录：id / seq / chapter / kind / hash / chars / created_at / parent /
branch / note / source / meta / text。

约定：
- 同分支、同 kind、同 hash 的连续记录自动去重，引擎重复跑不会刷版本；
- 恢复只新增一条 `branch` 版本并把 parent 指向原版本，不删除、不覆盖任何旧版本；
- 差异比较按段落（空行分段）做，返回 SequenceMatcher 的 opcodes，供页面渲染。
"""

from __future__ import annotations

import difflib
import os
from typing import Any, Dict, List, Optional, Union

from ..quality.style import split_paragraphs
from ..util import atomic_write_json, ensure_dir, now_iso, read_json, sha1_of
from .project import ProjectStore

VERSION_KINDS = ("draft", "final", "revision", "branch")
KIND_LABELS = {"draft": "草稿", "final": "终稿", "revision": "修订", "branch": "分支"}
BRANCH_MAIN = "main"

StoreLike = Union[ProjectStore, str]


def _root(store: StoreLike) -> str:
    if isinstance(store, ProjectStore):
        return store.root
    return os.path.abspath(str(store))


def chapter_dir(store: StoreLike, chapter: int) -> str:
    return os.path.join(_root(store), "versions", f"{int(chapter):04d}")


def _read_records(store: StoreLike, chapter: int) -> List[Dict[str, Any]]:
    directory = chapter_dir(store, chapter)
    if not os.path.isdir(directory):
        return []
    rows: List[Dict[str, Any]] = []
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".json") or not name[:-5].isdigit():
            continue
        data = read_json(os.path.join(directory, name), None)
        if isinstance(data, dict) and data.get("text") is not None:
            rows.append(data)
    rows.sort(key=lambda item: int(item.get("seq") or 0))
    return rows


def summarize(row: Dict[str, Any]) -> Dict[str, Any]:
    """版本摘要：不含全文，供列表展示。"""
    if not row:
        return {}
    text = str(row.get("text") or "")
    return {
        "id": row.get("id"),
        "seq": int(row.get("seq") or 0),
        "chapter": int(row.get("chapter") or 0),
        "kind": row.get("kind") or "draft",
        "hash": row.get("hash") or "",
        "chars": int(row.get("chars") or len(text)),
        "created_at": row.get("created_at") or "",
        "parent": row.get("parent"),
        "branch": row.get("branch") or BRANCH_MAIN,
        "note": row.get("note") or "",
        "source": row.get("source") or "",
        "preview": text.strip().splitlines()[0][:60] if text.strip() else "",
    }


# --------------------------------------------------------------------------- 写入


def record_version(
    store: StoreLike,
    chapter: int,
    text: str,
    kind: str = "draft",
    *,
    note: str = "",
    parent: Optional[str] = None,
    branch: str = BRANCH_MAIN,
    source: str = "",
    meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """写入一条版本；空文本或与上一条完全相同时跳过，返回已有/新记录。"""
    if kind not in VERSION_KINDS:
        raise ValueError(f"未知版本类型：{kind}")
    cleaned = (text or "").strip()
    if not cleaned:
        return {}
    branch = branch or BRANCH_MAIN
    records = _read_records(store, chapter)
    digest = sha1_of(cleaned)
    if records:
        last = records[-1]
        if (last.get("hash") == digest and last.get("kind") == kind
                and (last.get("branch") or BRANCH_MAIN) == branch):
            return last

    directory = ensure_dir(chapter_dir(store, chapter))
    seq = int(records[-1].get("seq") or 0) + 1 if records else 1
    row: Dict[str, Any] = {
        "id": f"{seq:04d}",
        "seq": seq,
        "chapter": int(chapter),
        "kind": kind,
        "hash": digest,
        "chars": len(cleaned),
        "created_at": now_iso(),
        "parent": parent or (records[-1].get("id") if records else None),
        "branch": branch,
        "note": note,
        "source": source,
        "meta": dict(meta or {}),
        "text": cleaned,
    }
    atomic_write_json(os.path.join(directory, f"{seq:04d}.json"), row)
    return row


# --------------------------------------------------------------------------- 读取


def list_versions(store: StoreLike, chapter: int) -> List[Dict[str, Any]]:
    """版本摘要，最新在前。"""
    return [summarize(row) for row in reversed(_read_records(store, chapter))]


def load_version(store: StoreLike, chapter: int, version_id: str) -> Dict[str, Any]:
    records = _read_records(store, chapter)
    for row in records:
        if str(row.get("id")) == str(version_id):
            return row
    return {}


def latest_version(store: StoreLike, chapter: int, kind: Optional[str] = None) -> Dict[str, Any]:
    records = _read_records(store, chapter)
    if kind:
        records = [row for row in records if row.get("kind") == kind]
    return records[-1] if records else {}


def chapter_summary(store: StoreLike, chapter: int) -> Dict[str, Any]:
    rows = _read_records(store, chapter)
    counts = {kind: 0 for kind in VERSION_KINDS}
    for row in rows:
        kind = str(row.get("kind") or "draft")
        counts[kind] = counts.get(kind, 0) + 1
    return {
        "chapter": int(chapter),
        "total": len(rows),
        "counts": counts,
        "latest": summarize(rows[-1]) if rows else {},
    }


# --------------------------------------------------------------------------- 差异


def _paragraphs(text: str) -> List[str]:
    return [para for _start, _end, para in split_paragraphs(text or "")]


def diff_paragraphs(old_text: str, new_text: str) -> List[Dict[str, Any]]:
    """按段落比较两版正文，返回 opcodes（含 equal，便于页面展示上下文）。"""
    old_paras = _paragraphs(old_text)
    new_paras = _paragraphs(new_text)
    matcher = difflib.SequenceMatcher(a=old_paras, b=new_paras, autojunk=False)
    ops: List[Dict[str, Any]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        ops.append({
            "op": tag,
            "a_start": i1,
            "a_end": i2,
            "b_start": j1,
            "b_end": j2,
            "old": old_paras[i1:i2],
            "new": new_paras[j1:j2],
        })
    return ops


def diff_stats(ops: List[Dict[str, Any]]) -> Dict[str, int]:
    stats = {"added": 0, "removed": 0, "changed": 0, "unchanged": 0}
    for op in ops or []:
        tag = op.get("op")
        old_count = int(op.get("a_end") or 0) - int(op.get("a_start") or 0)
        new_count = int(op.get("b_end") or 0) - int(op.get("b_start") or 0)
        if tag == "equal":
            stats["unchanged"] += old_count
        elif tag == "insert":
            stats["added"] += new_count
        elif tag == "delete":
            stats["removed"] += old_count
        elif tag == "replace":
            stats["changed"] += max(old_count, new_count)
    return stats


def diff_versions(store: StoreLike, chapter: int, old_id: str,
                  new_id: str) -> Dict[str, Any]:
    old = load_version(store, chapter, old_id)
    new = load_version(store, chapter, new_id)
    if not old or not new:
        raise ValueError(f"版本不存在：{old_id if not old else new_id}")
    ops = diff_paragraphs(old.get("text") or "", new.get("text") or "")
    return {
        "chapter": int(chapter),
        "old": summarize(old),
        "new": summarize(new),
        "ops": ops,
        "stats": diff_stats(ops),
    }


# --------------------------------------------------------------------------- 恢复


def restore_as_branch(store: StoreLike, chapter: int, version_id: str,
                      *, note: str = "") -> Dict[str, Any]:
    """把某个历史版本恢复成新分支：只新增记录，旧版本与正文文件都不动。"""
    source = load_version(store, chapter, version_id)
    if not source:
        raise ValueError(f"版本不存在：{version_id}")
    branch = f"restore-{version_id}"
    row = record_version(
        store,
        chapter,
        source.get("text") or "",
        "branch",
        note=note or f"从版本 {version_id} 恢复为新分支",
        parent=str(version_id),
        branch=branch,
        source=str(source.get("kind") or ""),
        meta={"restored_from": version_id},
    )
    return row
