# ainovel/retrieval/__init__.py
# -*- coding: utf-8 -*-
"""检索层（v0.2）：Chroma/本地向量库 + 嵌入 + 三集合 + 关键词降级 + 重排接口。

对外只暴露少量函数，引擎侧不关心后端：

    ensure_index(store)                       # 校验签名，必要时显式重建
    index_chapter(store, chapter, text, meta) # 同章先删后插（幂等）
    search(store, query, chapter=3)           # 向量检索；不可用时回退关键词
    rebuild(store)                            # 按终稿/设定库/知识库重建
    index_status(store)                       # 后端、签名、各集合条数
"""

from __future__ import annotations

from .index import (
    COLLECTIONS,
    RetrievalResult,
    delete_chapter_docs,
    ensure_index,
    index_chapter,
    index_knowledge,
    index_settings,
    index_status,
    rebuild,
    search,
    retrieval_config,
)

__all__ = [
    "COLLECTIONS",
    "RetrievalResult",
    "delete_chapter_docs",
    "ensure_index",
    "index_chapter",
    "index_knowledge",
    "index_settings",
    "index_status",
    "rebuild",
    "search",
    "retrieval_config",
]
