# ainovel/engine/indexer.py
# -*- coding: utf-8 -*-
"""轻量索引（v0.1 占位实现）。

技术方案里 P4 是「Chroma 向量 + BM25 + 重排」。第一阶段不引入向量依赖，
先用「中文 2-gram 倒排」完成同样接口：写入章节切块、按关键词召回、带来源。
后续替换为 retrieval/index.py 时，引擎侧只需保持 chunk/search 的签名。
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Set

from ..store.project import ProjectStore
from ..util import atomic_write_json, ensure_dir, now_iso, read_json, sha1_of

CHUNK_SIZE = 450
CHUNK_OVERLAP = 60


def _tokens(text: str) -> Set[str]:
    cjk = re.findall(r"[\u4e00-\u9fff]", text or "")
    bigrams = {"".join(cjk[i : i + 2]) for i in range(len(cjk) - 1)}
    words = {w.lower() for w in re.findall(r"[A-Za-z0-9_]{2,}", text or "")}
    return bigrams | words


def chunk_text(text: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> List[str]:
    clean = re.sub(r"\s+", " ", text or "").strip()
    if not clean:
        return []
    chunks: List[str] = []
    step = max(1, size - overlap)
    for start in range(0, len(clean), step):
        piece = clean[start : start + size].strip()
        if len(piece) < 40 and chunks:
            break
        if piece:
            chunks.append(piece)
        if start + size >= len(clean):
            break
    return chunks


def _chunks_path(store: ProjectStore) -> str:
    return os.path.join(store.paths.index_dir, "chunks.jsonl")


def _meta_path(store: ProjectStore) -> str:
    return os.path.join(store.paths.index_dir, "meta.json")


def _read_chunks(store: ProjectStore) -> List[Dict[str, Any]]:
    path = _chunks_path(store)
    if not os.path.isfile(path):
        return []
    rows: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                rows.append(data)
    return rows


def index_meta(store: ProjectStore) -> Dict[str, Any]:
    return read_json(_meta_path(store), {}) or {
        "schema": 1,
        "backend": "keyword-bigram",
        "chunking": {"size": CHUNK_SIZE, "overlap": CHUNK_OVERLAP},
        "chapters_indexed": 0,
    }


def update_index(store: ProjectStore, chapter: int, text: str) -> Dict[str, Any]:
    """追加本章切块；同一章重复提交时按内容哈希跳过（幂等）。"""
    ensure_dir(store.paths.index_dir)
    rows = _read_chunks(store)
    existing_hashes = {row.get("hash") for row in rows if row.get("chapter") == chapter}
    added = 0
    for idx, piece in enumerate(chunk_text(text)):
        digest = sha1_of(chapter, idx, piece)
        if digest in existing_hashes:
            continue
        rows.append(
            {
                "id": f"{chapter:04d}-{idx:03d}",
                "chapter": chapter,
                "idx": idx,
                "hash": digest,
                "chars": len(piece),
                "text": piece,
            }
        )
        added += 1
    tmp = _chunks_path(store) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    os.replace(tmp, _chunks_path(store))

    meta = index_meta(store)
    meta.update(
        {
            "schema": 1,
            "backend": "keyword-bigram",
            "chunking": {"size": CHUNK_SIZE, "overlap": CHUNK_OVERLAP},
            "chapters_indexed": len({row.get("chapter") for row in rows}),
            "updated_at": now_iso(),
            "embedding": None,
            "note": "v0.1 关键词索引；替换向量库时需重建（index/meta.json 签名）",
        }
    )
    atomic_write_json(_meta_path(store), meta)
    return {"added": added, "chapters_indexed": meta["chapters_indexed"]}


def build_query(plan: Dict[str, Any], projection: Dict[str, Any]) -> str:
    """查询由章表字段直接拼装，不额外调用模型。"""
    parts: List[str] = []
    parts.extend(str(c) for c in (plan.get("characters_involved") or []))
    for key in ("location", "story_time", "goal", "conflict", "turn"):
        if plan.get(key):
            parts.append(str(plan[key]))
    parts.extend(str(item) for item in (plan.get("key_items") or []))
    for thread in (projection.get("threads") or {}).values():
        if thread.get("status") in ("open", "advanced") and thread.get("title"):
            parts.append(str(thread["title"]))
    return " ".join(parts)


def search_index(
    store: ProjectStore,
    query: str,
    *,
    chapter: int,
    k: int = 6,
    max_per_chapter: int = 2,
) -> List[Dict[str, Any]]:
    rows = _read_chunks(store)
    if not rows or not query.strip():
        return []
    query_tokens = _tokens(query)
    if not query_tokens:
        return []
    scored: List[Dict[str, Any]] = []
    for row in rows:
        row_chapter = int(row.get("chapter") or 0)
        if row_chapter >= chapter:  # 只召回历史章节
            continue
        tokens = _tokens(row.get("text") or "")
        if not tokens:
            continue
        overlap = len(tokens & query_tokens)
        if overlap == 0:
            continue
        score = overlap / (len(tokens) ** 0.5)
        scored.append({"chapter": row_chapter, "idx": row.get("idx"), "score": round(score, 4),
                       "text": (row.get("text") or "")[:300]})
    scored.sort(key=lambda item: item["score"], reverse=True)
    chosen: List[Dict[str, Any]] = []
    per_chapter: Dict[int, int] = {}
    for item in scored:
        count = per_chapter.get(item["chapter"], 0)
        if count >= max_per_chapter:
            continue
        per_chapter[item["chapter"]] = count + 1
        item["source"] = f"{item['chapter']:04d}#{item['idx']}"
        chosen.append(item)
        if len(chosen) >= k:
            break
    return chosen


def rebuild_index(store: ProjectStore) -> Dict[str, Any]:
    """按 chapters/ 下现有终稿重建关键词索引。"""
    path = _chunks_path(store)
    if os.path.exists(path):
        os.remove(path)
    count = 0
    chapters_dir = store.paths.chapters_dir
    if os.path.isdir(chapters_dir):
        for name in sorted(os.listdir(chapters_dir)):
            match = re.match(r"^(\d{4})\.md$", name)
            if not match:
                continue
            chapter = int(match.group(1))
            with open(os.path.join(chapters_dir, name), "r", encoding="utf-8") as f:
                update_index(store, chapter, f.read())
            count += 1
    return {"rebuilt_chapters": count, "meta": index_meta(store)}
