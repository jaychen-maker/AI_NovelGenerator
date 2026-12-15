# ainovel/quality/merge.py
# -*- coding: utf-8 -*-
"""问题合并：规则 / 文风 / LLM 评审去重、忽略过滤、按严重度排序。

体检中心同时有规则结果和 reviewer 评审结果，两边可能对同一段同一句给出
措辞相近的问题。合并时以规则结果为准，评审里重复的条目丢弃。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

from ..util import sha1_of

SEVERITY_ORDER = {"blocker": 0, "major": 1, "minor": 2}
_PUNCT_RE = re.compile(r"[\s，。！？、；：“”‘’「」『』（）()《》〈〉\-—…,.!?;:'\"]+")


def normalize_message(message: Any) -> str:
    return _PUNCT_RE.sub("", str(message or "")).lower()


def issue_key(chapter: int, issue: Dict[str, Any]) -> str:
    return sha1_of(chapter, issue.get("code"), issue.get("paragraph"),
                   (issue.get("message") or "")[:60])[:16]


def _dedupe_key(chapter: int, paragraph: Any, message: Any) -> tuple:
    para = paragraph if isinstance(paragraph, int) else None
    return (int(chapter or 0), para, normalize_message(message)[:40])


def merge_issues(
    rule_items: Iterable[Dict[str, Any]],
    review_items: Iterable[Dict[str, Any]] = (),
    *,
    ignored_keys: Optional[Iterable[str]] = None,
) -> List[Dict[str, Any]]:
    """规则优先合并评审结果；同章同段同义消息只保留第一条。"""
    ignored = set(ignored_keys or ())
    rows: List[Dict[str, Any]] = []
    seen: set = set()
    for items, default_kind in ((rule_items, "rule"), (review_items, "reviewer")):
        for raw in items or ():
            data = dict(raw)
            chapter = int(data.get("chapter") or 0)
            data["chapter"] = chapter
            data.setdefault("kind", default_kind)
            data["key"] = data.get("key") or issue_key(chapter, data)
            data["ignored"] = data["key"] in ignored
            marker = _dedupe_key(chapter, data.get("paragraph"), data.get("message"))
            if marker in seen:
                continue
            seen.add(marker)
            rows.append(data)
    rows.sort(key=lambda item: (
        SEVERITY_ORDER.get(item.get("severity"), 3),
        int(item.get("chapter") or 0),
        item.get("paragraph") if isinstance(item.get("paragraph"), int) else 9999,
    ))
    return rows
