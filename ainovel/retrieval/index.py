# ainovel/retrieval/index.py
# -*- coding: utf-8 -*-
"""三集合向量索引的编排：chapters / settings / knowledge。

关键约定（v0.2）：
- 同一章先删后插，重复提交不会产生重复块；
- `index/meta.json` 里保存签名（后端 + 嵌入 provider/model/dim/normalize + 切块参数），
  签名不一致就显式失效并全量重建（换嵌入模型必须重建）；
- 向量后端不可用、索引过期或嵌入失败时自动回退关键词检索，绝不阻断写作；
- 检索结果统一带 chapter / type / cast / scene / source 元数据，便于上下文标注来源。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..store import bible
from ..store.project import DEFAULT_RETRIEVAL, ProjectStore
from ..util import atomic_write_json, now_iso, read_json, sha1_of
from .backends import BaseVectorBackend, open_backend
from .embeddings import build_embedder
from .rerank import NoopReranker, build_reranker

COLLECTIONS = ("chapters", "settings", "knowledge")
INDEX_SCHEMA = 2
KNOWLEDGE_EXTS = (".md", ".txt", ".markdown")

# 内置示例（demo）实体：真实项目里出现即视为污染，索引与检索两侧都过滤
DEMO_ENTITIES = ("沈砚", "沈三", "苏明远", "阿棠", "沈崇", "青石巷", "寒铁匕首", "檀香信")


def _is_demo_text(*values: Any) -> bool:
    blob = " ".join(str(value or "") for value in values)
    return any(name in blob for name in DEMO_ENTITIES)


def _drop_demo_rows(store: ProjectStore, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if store.is_demo():
        return rows
    return [row for row in rows if not _is_demo_text(row.get("text"), row.get("cast"),
                                                     row.get("scene"), row.get("title"))]


def _drop_demo_hits(store: ProjectStore, hits: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if store.is_demo():
        return hits
    return [hit for hit in hits if not _is_demo_text(hit.get("text"), hit.get("cast"),
                                                     hit.get("scene"))]


def _merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def retrieval_config(store: ProjectStore, override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = _merge(DEFAULT_RETRIEVAL, (store.settings() or {}).get("retrieval") or {})
    if override:
        cfg = _merge(cfg, override)
    return cfg


@dataclass
class RetrievalResult:
    hits: List[Dict[str, Any]] = field(default_factory=list)
    backend: str = "keyword"
    query: str = ""
    degraded: List[str] = field(default_factory=list)
    rerank: str = "none"
    k: int = 0

    def sources(self) -> List[str]:
        return [str(item.get("source") or "") for item in self.hits if item.get("source")]


# --------------------------------------------------------------------------- meta / 签名


def _meta_path(store: ProjectStore) -> str:
    return os.path.join(store.paths.index_dir, "meta.json")


def read_meta(store: ProjectStore) -> Dict[str, Any]:
    return read_json(_meta_path(store), {}) or {}


def _signature(backend_name: str, embedding: Dict[str, Any], chunking: Dict[str, Any]) -> str:
    payload = {
        "schema": INDEX_SCHEMA,
        "backend": backend_name,
        "embedding": {
            "provider": embedding.get("provider"),
            "interface_format": embedding.get("interface_format"),
            "base_url": embedding.get("base_url"),
            "model": embedding.get("model"),
            "dim": embedding.get("dim"),
            "normalize": embedding.get("normalize"),
        },
        "chunking": {"size": chunking.get("size"), "overlap": chunking.get("overlap")},
    }
    return sha1_of(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str))[:16]


def expected_signature(store: ProjectStore, backend_name: str, embedding: Dict[str, Any],
                       cfg: Optional[Dict[str, Any]] = None) -> str:
    cfg = cfg or retrieval_config(store)
    return _signature(backend_name, embedding, cfg.get("chunking") or {})


def _write_meta(store: ProjectStore, updates: Dict[str, Any]) -> Dict[str, Any]:
    meta = read_meta(store)
    meta.update(updates)
    meta["updated_at"] = now_iso()
    atomic_write_json(_meta_path(store), meta)
    return meta


# --------------------------------------------------------------------------- 文档构造


def _chunk(text: str, chunking: Dict[str, Any]) -> List[str]:
    from ..engine.indexer import chunk_text

    return chunk_text(text, int(chunking.get("size") or 450), int(chunking.get("overlap") or 60))


def _chapter_rows(chapter: int, text: str, meta: Dict[str, Any],
                  chunking: Dict[str, Any]) -> List[Dict[str, Any]]:
    cast = meta.get("cast") or meta.get("characters") or []
    if isinstance(cast, (list, tuple)):
        cast = ",".join(str(item) for item in cast)
    rows: List[Dict[str, Any]] = []
    for idx, piece in enumerate(_chunk(text, chunking)):
        rows.append({
            "id": f"ch{int(chapter):04d}-{idx:03d}",
            "text": piece,
            "metadata": {
                "chapter": int(chapter),
                "type": "chapter",
                "cast": cast or "",
                "scene": str(meta.get("scene") or meta.get("location") or ""),
                "title": str(meta.get("title") or ""),
                "idx": idx,
                "source": f"{int(chapter):04d}#{idx}",
            },
        })
    return rows


def _settings_rows(store: ProjectStore, chunking: Dict[str, Any]) -> List[Dict[str, Any]]:
    if not bible.bible_exists(store.root):
        return []
    docs = bible.load_bible_docs(store.root)
    rows: List[Dict[str, Any]] = []

    def add(doc_id: str, text: str, doc_type: str, cast: str = "", scene: str = "",
            source: str = "") -> None:
        text = (text or "").strip()
        if not text:
            return
        for idx, piece in enumerate(_chunk(text, chunking)):
            rows.append({
                "id": f"{doc_id}-{idx:02d}" if idx else doc_id,
                "text": piece,
                "metadata": {
                    "chapter": 0,
                    "type": doc_type,
                    "cast": cast,
                    "scene": scene,
                    "idx": idx,
                    "source": source or doc_id,
                },
            })

    for char in (docs.get("characters") or {}).get("characters") or []:
        if not isinstance(char, dict) or not char.get("id"):
            continue
        pieces = [f"{char.get('name')}（{char.get('id')}）"]
        if char.get("status"):
            pieces.append(f"状态 {char['status']}")
        if char.get("location"):
            pieces.append(f"位置 {char['location']}")
        if char.get("description"):
            pieces.append(str(char["description"]))
        if char.get("psychology"):
            pieces.append(f"心理 {char['psychology']}")
        inventory = char.get("inventory") or []
        if inventory:
            pieces.append("持有 " + "、".join(
                f"{item.get('item')}({item.get('state') or '正常'})"
                for item in inventory if isinstance(item, dict) and item.get("item")
            ))
        add(f"char-{char['id']}", "；".join(pieces), "character", cast=str(char.get("name") or ""),
            scene=str(char.get("location") or ""), source=f"story_bible/characters/{char['id']}")

    world = docs.get("world") or {}
    for rule in world.get("rules") or []:
        if isinstance(rule, dict) and rule.get("statement"):
            add(f"rule-{rule.get('id') or sha1_of(rule.get('statement'))[:8]}",
                f"[{rule.get('id')}] {rule['statement']}", "rule",
                source=f"story_bible/world/rules/{rule.get('id')}")
    for place in world.get("geography") or []:
        if isinstance(place, dict) and place.get("name"):
            add(f"place-{place.get('id') or sha1_of(place['name'])[:8]}",
                f"{place['name']}：{place.get('description') or ''}", "place",
                scene=str(place["name"]), source=f"story_bible/world/geography/{place.get('id')}")

    for thread in (docs.get("threads") or {}).get("threads") or []:
        if isinstance(thread, dict) and thread.get("id"):
            add(f"thread-{thread['id']}",
                f"{thread.get('id')}《{thread.get('title')}》{thread.get('detail') or ''} 状态 {thread.get('status')}",
                "thread", source=f"story_bible/threads/{thread['id']}")

    for relation in (docs.get("relations") or {}).get("relations") or []:
        if isinstance(relation, dict) and relation.get("from") and relation.get("to"):
            add(f"rel-{relation.get('id') or sha1_of(relation.get('from'), relation.get('to'))[:8]}",
                f"{relation['from']} → {relation['to']}：{relation.get('type') or '未知'}"
                f"（极性 {relation.get('polarity')}）",
                "relation", source=f"story_bible/relations/{relation.get('id')}")
    return rows


def _knowledge_rows(store: ProjectStore, chunking: Dict[str, Any]) -> List[Dict[str, Any]]:
    root = store.paths.p("knowledge")
    if not os.path.isdir(root):
        return []
    rows: List[Dict[str, Any]] = []
    for base, _dirs, files in os.walk(root):
        for name in sorted(files):
            if not name.lower().endswith(KNOWLEDGE_EXTS):
                continue
            path = os.path.join(base, name)
            rel = os.path.relpath(path, store.root).replace(os.sep, "/")
            try:
                with open(path, "r", encoding="utf-8") as f:
                    text = f.read()
            except (OSError, UnicodeDecodeError):
                continue
            prefix = "kb-" + sha1_of(rel)[:8]
            for idx, piece in enumerate(_chunk(text, chunking)):
                rows.append({
                    "id": f"{prefix}-{idx:03d}",
                    "text": piece,
                    "metadata": {
                        "chapter": 0,
                        "type": "knowledge",
                        "cast": "",
                        "scene": "",
                        "idx": idx,
                        "source": rel,
                    },
                })
    return rows


# --------------------------------------------------------------------------- 写入


def _open(index_dir: str, backend_cfg: str) -> Tuple[Optional[BaseVectorBackend], str, str]:
    return open_backend(index_dir, backend_cfg)


def _embed(store: ProjectStore, cfg: Dict[str, Any]):
    return build_embedder(cfg.get("embedding") or {})


def _backend_counts(backend: BaseVectorBackend) -> Dict[str, int]:
    return {name: backend.count(name) for name in COLLECTIONS}


def index_chapter(store: ProjectStore, chapter: int, text: str,
                  meta: Optional[Dict[str, Any]] = None,
                  cfg_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """同章先删后插，保证重复提交幂等。"""
    cfg = retrieval_config(store, cfg_override)
    backend, backend_name, note = _open(store.paths.index_dir, cfg.get("backend") or "auto")
    if backend is None:
        if str(cfg.get("backend") or "").lower() == "keyword":
            return {"ok": True, "backend": "keyword", "added": 0, "reason": "keyword_only"}
        return {"ok": False, "backend": "keyword", "reason": note or "向量后端不可用", "added": 0}
    embedder, info, embed_reason = _embed(store, cfg)
    if embedder is None:
        return {"ok": False, "backend": backend_name, "reason": embed_reason, "added": 0}

    rows = _chapter_rows(chapter, text, meta or {}, cfg.get("chunking") or {})
    rows = _drop_demo_rows(store, rows)
    if not rows:
        return {"ok": True, "backend": backend_name, "added": 0, "removed": 0}
    try:
        vectors = embedder.embed_documents([row["text"] for row in rows])
        for row, vector in zip(rows, vectors):
            row["vector"] = vector
        removed = backend.delete_chapter("chapters", chapter)
        backend.upsert("chapters", rows)
    except Exception as error:  # 嵌入/后端异常都不阻断 commit
        return {"ok": False, "backend": backend_name, "reason": f"{type(error).__name__}: {error}",
                "added": 0}

    meta_doc = read_meta(store)
    vector_meta = dict(meta_doc.get("vector") or {})
    vector_meta.update({
        "backend": backend_name,
        "embedding": info,
        "collections": _backend_counts(backend),
        "updated_at": now_iso(),
    })
    _write_meta(store, {"schema": max(INDEX_SCHEMA, int(meta_doc.get("schema") or 1)),
                        "vector": vector_meta,
                        "vector_chapters": vector_meta["collections"].get("chapters", 0)})
    return {"ok": True, "backend": backend_name, "added": len(rows), "removed": removed,
            "chapters": vector_meta["collections"].get("chapters", 0)}


def _replace_collection(store: ProjectStore, backend: BaseVectorBackend, collection: str,
                        rows: List[Dict[str, Any]], cfg: Dict[str, Any]) -> int:
    if collection in ("settings", "knowledge"):
        # 这两类文档 chapter=0，先清空再写，避免旧版本残留
        backend.delete_chapter(collection, 0)
    rows = _drop_demo_rows(store, rows)
    if not rows:
        return 0
    embedder, _info, reason = _embed(store, cfg)
    if embedder is None:
        raise RuntimeError(reason or "嵌入不可用")
    vectors = embedder.embed_documents([row["text"] for row in rows])
    for row, vector in zip(rows, vectors):
        row["vector"] = vector
    backend.upsert(collection, rows)
    return len(rows)


def index_settings(store: ProjectStore) -> Dict[str, Any]:
    cfg = retrieval_config(store)
    backend, backend_name, note = _open(store.paths.index_dir, cfg.get("backend") or "auto")
    if backend is None:
        return {"ok": False, "backend": "keyword", "reason": note, "added": 0}
    try:
        rows = _settings_rows(store, cfg.get("chunking") or {})
        added = _replace_collection(store, backend, "settings", rows, cfg)
    except Exception as error:
        return {"ok": False, "backend": backend_name, "reason": f"{type(error).__name__}: {error}",
                "added": 0}
    return {"ok": True, "backend": backend_name, "added": added}


def index_knowledge(store: ProjectStore) -> Dict[str, Any]:
    cfg = retrieval_config(store)
    backend, backend_name, note = _open(store.paths.index_dir, cfg.get("backend") or "auto")
    if backend is None:
        return {"ok": False, "backend": "keyword", "reason": note, "added": 0}
    try:
        rows = _knowledge_rows(store, cfg.get("chunking") or {})
        added = _replace_collection(store, backend, "knowledge", rows, cfg)
    except Exception as error:
        return {"ok": False, "backend": backend_name, "reason": f"{type(error).__name__}: {error}",
                "added": 0}
    return {"ok": True, "backend": backend_name, "added": added}


def delete_chapter_docs(store: ProjectStore, chapter: int) -> int:
    cfg = retrieval_config(store)
    backend, _name, _note = _open(store.paths.index_dir, cfg.get("backend") or "auto")
    if backend is None:
        return 0
    return backend.delete_chapter("chapters", chapter)


def rebuild(store: ProjectStore, *, reason: str = "manual",
            cfg_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """全量重建：关键词索引 + 三个向量集合，并把签名写回 index/meta.json。"""
    from ..engine.indexer import rebuild_index

    store.ensure_layout()
    cfg = retrieval_config(store, cfg_override)
    keyword = rebuild_index(store)
    backend, backend_name, note = _open(store.paths.index_dir, cfg.get("backend") or "auto")
    if backend is None:
        _write_meta(store, {
            "schema": INDEX_SCHEMA,
            "signature": None,
            "vector": {"backend": "keyword", "available": False, "reason": note or "向量后端不可用",
                       "embedding": cfg.get("embedding"), "chunking": cfg.get("chunking"),
                       "updated_at": now_iso(), "rebuild_reason": reason},
        })
        return {"ok": False, "backend": "keyword", "reason": note or "向量后端不可用",
                "rebuilt_reason": reason, "keyword": keyword}

    embedder, info, embed_reason = _embed(store, cfg)
    if embedder is None:
        _write_meta(store, {
            "schema": INDEX_SCHEMA,
            "signature": None,
            "vector": {"backend": backend_name, "available": False, "reason": embed_reason,
                       "embedding": cfg.get("embedding"), "chunking": cfg.get("chunking"),
                       "updated_at": now_iso(), "rebuild_reason": reason},
        })
        return {"ok": False, "backend": backend_name, "reason": embed_reason,
                "rebuilt_reason": reason, "keyword": keyword}

    chunking = cfg.get("chunking") or {}
    try:
        backend.reset()
        chapters = 0
        chapters_dir = store.paths.chapters_dir
        if os.path.isdir(chapters_dir):
            for name in sorted(os.listdir(chapters_dir)):
                match = re.match(r"^(\d{4})\.md$", name)
                if not match:
                    continue
                chapter = int(match.group(1))
                with open(os.path.join(chapters_dir, name), "r", encoding="utf-8") as f:
                    text = f.read()
                plan = store.chapter_plans().get(chapter) or {}
                rows = _chapter_rows(chapter, text, {
                    "cast": plan.get("characters_involved") or [],
                    "scene": plan.get("location"),
                    "title": plan.get("title"),
                }, chunking)
                if not rows:
                    continue
                vectors = embedder.embed_documents([row["text"] for row in rows])
                for row, vector in zip(rows, vectors):
                    row["vector"] = vector
                backend.upsert("chapters", rows)
                chapters += 1

        settings_rows = _settings_rows(store, chunking)
        if settings_rows:
            vectors = embedder.embed_documents([row["text"] for row in settings_rows])
            for row, vector in zip(settings_rows, vectors):
                row["vector"] = vector
            backend.upsert("settings", settings_rows)

        knowledge_rows = _knowledge_rows(store, chunking)
        if knowledge_rows:
            vectors = embedder.embed_documents([row["text"] for row in knowledge_rows])
            for row, vector in zip(knowledge_rows, vectors):
                row["vector"] = vector
            backend.upsert("knowledge", knowledge_rows)

        counts = _backend_counts(backend)
        signature = expected_signature(store, backend_name, info, cfg)
        meta = _write_meta(store, {
            "schema": INDEX_SCHEMA,
            "signature": signature,
            "vector": {
                "backend": backend_name,
                "available": True,
                "embedding": info,
                "chunking": chunking,
                "collections": counts,
                "rebuild_reason": reason,
                "updated_at": now_iso(),
            },
            "signature_meta": {
                "backend": backend_name,
                "embedding": {k: info.get(k) for k in ("provider", "model", "dim", "normalize")},
                "chunking": chunking,
            },
            "vector_chapters": counts.get("chapters", 0),
        })
        return {
            "ok": True,
            "backend": backend_name,
            "signature": signature,
            "rebuilt_reason": reason,
            "rebuilt_chapters": chapters,
            "collections": counts,
            "embedding": info,
            "keyword": keyword,
            "meta": meta,
        }
    except Exception as error:
        # 服务在构建后掉线、写死 dim 与真实向量不一致等：只降级，绝不冒泡中断写作
        failure = f"rebuild_failed：{type(error).__name__}: {error}"
        _write_meta(store, {
            "schema": INDEX_SCHEMA,
            "signature": None,
            "vector": {"backend": backend_name, "available": False, "reason": failure,
                       "embedding": cfg.get("embedding"), "chunking": chunking,
                       "updated_at": now_iso(), "rebuild_reason": reason},
        })
        return {"ok": False, "backend": backend_name, "reason": failure,
                "rebuilt_reason": reason, "keyword": keyword}


def ensure_index(store: ProjectStore, *, force: bool = False,
                 cfg_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """校验签名；缺失/不一致时重建。返回当前后端与状态（不抛异常）。"""
    cfg = retrieval_config(store, cfg_override)
    backend, backend_name, note = _open(store.paths.index_dir, cfg.get("backend") or "auto")
    if backend is None:
        _write_meta(store, {
            "schema": INDEX_SCHEMA,
            "vector": {"backend": "keyword", "available": False, "reason": note or "向量后端不可用",
                       "updated_at": now_iso()},
        })
        return {"ok": False, "backend": "keyword", "reason": note or "向量后端不可用", "rebuilt": False}
    embedder, info, embed_reason = _embed(store, cfg)
    if embedder is None:
        _write_meta(store, {
            "schema": INDEX_SCHEMA,
            "vector": {"backend": backend_name, "available": False, "reason": embed_reason,
                       "updated_at": now_iso()},
        })
        return {"ok": False, "backend": backend_name, "reason": embed_reason, "rebuilt": False}

    signature = expected_signature(store, backend_name, info, cfg)
    meta = read_meta(store)
    previous = meta.get("signature")
    if force or previous != signature:
        reason = "force" if force else ("signature_missing" if not previous else "signature_changed")
        result = rebuild(store, reason=reason, cfg_override=cfg_override)
        result["rebuilt"] = True
        result["previous_signature"] = previous
        return result
    return {
        "ok": True,
        "backend": backend_name,
        "signature": signature,
        "rebuilt": False,
        "collections": (meta.get("vector") or {}).get("collections") or {},
        "embedding": info,
    }


# --------------------------------------------------------------------------- 检索


def _keyword_fallback(store: ProjectStore, query: str, chapter: int, k: int,
                      degraded: List[str], reason: str,
                      cfg_override: Optional[Dict[str, Any]] = None) -> RetrievalResult:
    from ..engine.indexer import search_index

    cfg = retrieval_config(store, cfg_override)
    hits = search_index(store, query, chapter=chapter, k=k,
                        max_per_chapter=int(cfg.get("max_per_chapter") or 2))
    hits = _drop_demo_hits(store, hits)
    for hit in hits:
        hit.setdefault("type", "chapter")
        hit.setdefault("collection", "chapters")
    return RetrievalResult(hits=hits, backend="keyword", query=query,
                           degraded=list(degraded) + ([reason] if reason else []),
                           rerank="none", k=k)


def search(store: ProjectStore, query: str, *, chapter: int, k: Optional[int] = None,
           collections: Optional[Iterable[str]] = None,
           use_rerank: bool = True,
           cfg_override: Optional[Dict[str, Any]] = None) -> RetrievalResult:
    """先走向量检索；后端不可用、索引过期或嵌入失败时回退关键词。"""
    cfg = retrieval_config(store, cfg_override)
    k = int(k or cfg.get("query_k") or 6)
    targets = tuple(collections or COLLECTIONS)
    if not (query or "").strip():
        return RetrievalResult(query=query, k=k)

    backend, backend_name, note = _open(store.paths.index_dir, cfg.get("backend") or "auto")
    if backend is None:
        return _keyword_fallback(store, query, chapter, k, [], note or "向量后端不可用", cfg_override)

    embedder, info, embed_reason = _embed(store, cfg)
    if embedder is None:
        return _keyword_fallback(store, query, chapter, k, [], embed_reason or "嵌入不可用", cfg_override)

    meta = read_meta(store)
    signature = expected_signature(store, backend_name, info, cfg)
    if meta.get("signature") != signature:
        return _keyword_fallback(
            store, query, chapter, k, [],
            "index_stale：索引签名与当前嵌入/后端不一致，已回退关键词（下次 ensure_index 会重建）",
            cfg_override,
        )

    try:
        vector = embedder.embed_query(query)
    except Exception as error:
        return _keyword_fallback(store, query, chapter, k, [],
                                 f"embed_query_failed：{type(error).__name__}: {error}", cfg_override)

    hits: List[Dict[str, Any]] = []
    degraded: List[str] = []
    for collection in targets:
        try:
            found = backend.query(
                collection, vector, max(k * 3, 8),
                chapter_before=chapter if collection == "chapters" else None,
            )
        except Exception as error:
            degraded.append(f"query_failed:{collection}:{type(error).__name__}")
            continue
        for item in found:
            meta_item = item.get("metadata") or {}
            hits.append({
                "chapter": int(meta_item.get("chapter") or 0),
                "idx": meta_item.get("idx"),
                "type": meta_item.get("type") or ("chapter" if collection == "chapters" else collection),
                "collection": collection,
                "cast": meta_item.get("cast") or "",
                "scene": meta_item.get("scene") or "",
                "source": meta_item.get("source") or "",
                "text": str(item.get("text") or "")[:300],
                "score": float(item.get("score") or 0.0),
                "vector_score": float(item.get("score") or 0.0),
            })

    if not hits:
        return _keyword_fallback(store, query, chapter, k, degraded,
                                 "vector_no_hits：向量检索无命中，已用关键词补召", cfg_override)

    hits = _drop_demo_hits(store, hits)
    if not hits:
        return _keyword_fallback(store, query, chapter, k, degraded,
                                 "demo_filtered：检索命中均为内置示例内容，已过滤", cfg_override)

    reranker = build_reranker(cfg.get("rerank") or {}) if use_rerank else NoopReranker()
    ranked = reranker.rerank(query, hits, max(k * 2, 8))
    max_per_chapter = int(cfg.get("max_per_chapter") or 2)
    chosen: List[Dict[str, Any]] = []
    per_chapter: Dict[int, int] = {}
    for hit in ranked:
        if hit.get("collection") == "chapters":
            chapter_no = int(hit.get("chapter") or 0)
            if per_chapter.get(chapter_no, 0) >= max_per_chapter:
                continue
            per_chapter[chapter_no] = per_chapter.get(chapter_no, 0) + 1
        chosen.append(hit)
        if len(chosen) >= k:
            break
    return RetrievalResult(hits=chosen, backend=backend_name, query=query,
                           degraded=degraded, rerank=reranker.name, k=k)


def index_status(store: ProjectStore,
                 cfg_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = retrieval_config(store, cfg_override)
    meta = read_meta(store)
    vector = meta.get("vector") or {}
    return {
        "backend": vector.get("backend") or "keyword",
        "available": bool(vector.get("available")),
        "signature": meta.get("signature"),
        "embedding": vector.get("embedding") or cfg.get("embedding"),
        "collections": vector.get("collections") or {},
        "chunking": vector.get("chunking") or cfg.get("chunking"),
        "rerank": (cfg.get("rerank") or {}).get("mode"),
        "rebuilt_reason": vector.get("rebuild_reason"),
        "keyword_chapters": meta.get("chapters_indexed") or 0,
        "updated_at": meta.get("updated_at"),
    }
