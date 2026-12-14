# ainovel/retrieval/backends.py
# -*- coding: utf-8 -*-
"""向量后端：Chroma（可选依赖）与本地 JSONL 后端，接口一致。

- Chroma：`index/chroma/` 持久化，三个 collection，元数据过滤 chapter；
- 本地：`index/vectors/<collection>.jsonl`，纯 Python 余弦相似度，零依赖；
- 两者都支持「同章先删后插」与按章过滤，便于引擎保持幂等。
"""

from __future__ import annotations

import json
import math
import os
from typing import Any, Dict, List, Optional, Tuple

from ..util import atomic_write_json, ensure_dir


class BackendUnavailable(RuntimeError):
    """向量后端不可用（例如未安装 chromadb）。"""


def _normalize(vector: List[float]) -> List[float]:
    norm = math.sqrt(sum(float(v) * float(v) for v in vector))
    if norm <= 0:
        return [float(v) for v in vector]
    return [float(v) / norm for v in vector]


def _sanitize_metadata(meta: Dict[str, Any]) -> Dict[str, Any]:
    clean: Dict[str, Any] = {}
    for key, value in (meta or {}).items():
        if value is None:
            continue
        if isinstance(value, (str, int, float, bool)):
            clean[str(key)] = value
        elif isinstance(value, (list, tuple)):
            clean[str(key)] = ",".join(str(item) for item in value)
        else:
            clean[str(key)] = str(value)
    return clean


class BaseVectorBackend:
    name = "base"

    def upsert(self, collection: str, rows: List[Dict[str, Any]]) -> int:  # pragma: no cover
        raise NotImplementedError

    def delete_chapter(self, collection: str, chapter: int) -> int:  # pragma: no cover
        raise NotImplementedError

    def query(self, collection: str, vector: List[float], k: int,
              *, chapter_before: Optional[int] = None) -> List[Dict[str, Any]]:  # pragma: no cover
        raise NotImplementedError

    def count(self, collection: str) -> int:  # pragma: no cover
        raise NotImplementedError

    def reset(self) -> None:  # pragma: no cover
        raise NotImplementedError


class LocalVectorBackend(BaseVectorBackend):
    """文件型向量库：适合个人长篇（几千到几万块）与离线测试。"""

    name = "local"

    def __init__(self, index_dir: str) -> None:
        self.root = os.path.join(index_dir, "vectors")
        ensure_dir(self.root)

    def _path(self, collection: str) -> str:
        return os.path.join(self.root, f"{collection}.jsonl")

    def _read(self, collection: str) -> List[Dict[str, Any]]:
        path = self._path(collection)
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
                if isinstance(data, dict) and data.get("id"):
                    rows.append(data)
        return rows

    def _write(self, collection: str, rows: List[Dict[str, Any]]) -> None:
        path = self._path(collection)
        ensure_dir(os.path.dirname(path))
        text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)

    def upsert(self, collection: str, rows: List[Dict[str, Any]]) -> int:
        if not rows:
            return 0
        existing = {row["id"]: row for row in self._read(collection)}
        for row in rows:
            existing[str(row["id"])] = {
                "id": str(row["id"]),
                "text": row.get("text") or "",
                "vector": _normalize([float(v) for v in (row.get("vector") or [])]),
                "metadata": _sanitize_metadata(row.get("metadata") or {}),
            }
        self._write(collection, list(existing.values()))
        return len(rows)

    def delete_chapter(self, collection: str, chapter: int) -> int:
        rows = self._read(collection)
        kept = [row for row in rows if int((row.get("metadata") or {}).get("chapter") or 0) != int(chapter)]
        removed = len(rows) - len(kept)
        if removed:
            self._write(collection, kept)
        return removed

    def query(self, collection: str, vector: List[float], k: int,
              *, chapter_before: Optional[int] = None) -> List[Dict[str, Any]]:
        query = _normalize([float(v) for v in vector])
        hits: List[Dict[str, Any]] = []
        for row in self._read(collection):
            meta = row.get("metadata") or {}
            chapter = int(meta.get("chapter") or 0)
            if chapter_before is not None and chapter and chapter >= int(chapter_before):
                continue
            stored = row.get("vector") or []
            if not stored:
                continue
            score = sum(a * b for a, b in zip(query, stored))
            hits.append({"id": row["id"], "text": row.get("text") or "", "metadata": meta,
                         "score": round(float(score), 6)})
        hits.sort(key=lambda item: item["score"], reverse=True)
        return hits[:max(1, int(k))]

    def count(self, collection: str) -> int:
        return len(self._read(collection))

    def reset(self) -> None:
        if not os.path.isdir(self.root):
            return
        for name in os.listdir(self.root):
            if name.endswith(".jsonl") or name.endswith(".jsonl.tmp"):
                try:
                    os.remove(os.path.join(self.root, name))
                except OSError:
                    pass


class ChromaBackend(BaseVectorBackend):
    """Chroma 持久化后端；未安装 chromadb 时构造即抛 BackendUnavailable。"""

    name = "chroma"

    def __init__(self, index_dir: str) -> None:
        try:
            import chromadb  # type: ignore
        except Exception as error:  # pragma: no cover - 取决于环境
            raise BackendUnavailable(f"未安装 chromadb：{type(error).__name__}: {error}") from error
        path = os.path.join(index_dir, "chroma")
        ensure_dir(path)
        self._client = chromadb.PersistentClient(path=path)

    def _collection(self, name: str):
        return self._client.get_or_create_collection(name=name, metadata={"hnsw:space": "cosine"})

    def upsert(self, collection: str, rows: List[Dict[str, Any]]) -> int:
        if not rows:
            return 0
        target = self._collection(collection)
        target.upsert(
            ids=[str(row["id"]) for row in rows],
            embeddings=[[float(v) for v in (row.get("vector") or [])] for row in rows],
            documents=[row.get("text") or "" for row in rows],
            metadatas=[_sanitize_metadata(row.get("metadata") or {}) for row in rows],
        )
        return len(rows)

    def delete_chapter(self, collection: str, chapter: int) -> int:
        target = self._collection(collection)
        existing = target.get(where={"chapter": int(chapter)}, include=[])
        ids = existing.get("ids") or []
        if ids:
            target.delete(where={"chapter": int(chapter)})
        return len(ids)

    def query(self, collection: str, vector: List[float], k: int,
              *, chapter_before: Optional[int] = None) -> List[Dict[str, Any]]:
        target = self._collection(collection)
        total = target.count()
        if total <= 0:
            return []
        where = {"chapter": {"$lt": int(chapter_before)}} if chapter_before else None
        n = max(1, min(int(k), total))
        try:
            result = target.query(query_embeddings=[list(vector)], n_results=n, where=where,
                                  include=["documents", "metadatas", "distances"])
        except Exception:  # pragma: no cover - 旧版 chroma 对空 where 较敏感
            result = target.query(query_embeddings=[list(vector)], n_results=n,
                                  include=["documents", "metadatas", "distances"])
        hits: List[Dict[str, Any]] = []
        ids = (result.get("ids") or [[]])[0]
        docs = (result.get("documents") or [[]])[0]
        metas = (result.get("metadatas") or [[]])[0]
        dists = (result.get("distances") or [[]])[0]
        for idx, item_id in enumerate(ids):
            distance = float(dists[idx]) if idx < len(dists) else 1.0
            score = max(0.0, 1.0 - distance)
            hits.append({
                "id": str(item_id),
                "text": docs[idx] if idx < len(docs) else "",
                "metadata": metas[idx] if idx < len(metas) else {},
                "score": round(score, 6),
            })
        return hits

    def count(self, collection: str) -> int:
        return int(self._collection(collection).count())

    def reset(self) -> None:
        for name in ("chapters", "settings", "knowledge"):
            try:  # pragma: no cover - 依赖 chroma 版本
                self._client.delete_collection(name)
            except Exception:
                pass


def open_backend(index_dir: str, backend: str = "auto") -> Tuple[Optional[BaseVectorBackend], str, str]:
    """按配置打开后端；返回 (后端实例 | None, 实际后端名, 失败/降级原因)。"""
    key = str(backend or "auto").lower()
    if key == "keyword":
        return None, "keyword", "配置为 keyword：只使用关键词检索"
    if key == "local":
        return LocalVectorBackend(index_dir), "local", ""
    if key == "chroma":
        try:
            return ChromaBackend(index_dir), "chroma", ""
        except BackendUnavailable as error:
            return None, "keyword", str(error)
    try:
        return ChromaBackend(index_dir), "chroma", ""
    except BackendUnavailable as error:
        return LocalVectorBackend(index_dir), "local", f"chromadb 不可用，改用本地向量库：{error}"
