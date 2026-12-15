# ainovel/quality/reviser.py
# -*- coding: utf-8 -*-
"""只改问题 span 的修订：把命中段落交给主笔改写，再按段号原地替换。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from ..domain import Issue
from .style import split_paragraphs


def revision_blocks(
    text: str,
    issues: List[Issue],
    *,
    max_paragraphs: int = 6,
) -> List[Dict[str, Any]]:
    """收集需要改写的段落（去重、按段号排序、最多 max_paragraphs 段）。"""
    paragraphs = split_paragraphs(text)
    if not paragraphs:
        return []
    indices: List[int] = []
    for issue in issues:
        if issue.paragraph is None:
            continue
        if 0 <= issue.paragraph < len(paragraphs) and issue.paragraph not in indices:
            indices.append(issue.paragraph)
    indices = sorted(indices)[:max_paragraphs]
    return [
        {"index": idx, "text": paragraphs[idx][2]}
        for idx in indices
    ]


def apply_revisions(text: str, revised: List[Dict[str, Any]]) -> Tuple[str, int]:
    """按段号替换正文；返回 (新文本, 实际替换段数)。

    只允许替换已有段落，不允许插入新段或改变段数——保证「只改 span」。
    """
    paragraphs = split_paragraphs(text)
    if not paragraphs:
        return text, 0
    updated = [para for _start, _end, para in paragraphs]
    replaced = 0
    for item in revised or []:
        try:
            idx = int(item.get("index"))
        except (TypeError, ValueError):
            continue
        new_text = str(item.get("text") or "").strip()
        if not new_text or idx < 0 or idx >= len(updated):
            continue
        if new_text == updated[idx]:
            continue
        updated[idx] = new_text
        replaced += 1
    if replaced == 0:
        return text, 0
    return "\n\n".join(updated), replaced


def apply_span_revision(text: str, span: Optional[List[int]], replacement: str) -> Tuple[str, bool]:
    """把 [start, end) 的原文替换成 replacement；返回 (新文本, 是否真正替换)。

    只接受落在正文范围内的 span，越界、空 span 或替换后无变化都返回 False，
    保证写作台的「应用修订建议」不会误删其它内容。
    """
    if not span or len(span) != 2:
        return text, False
    try:
        start, end = int(span[0]), int(span[1])
    except (TypeError, ValueError):
        return text, False
    source = text or ""
    if start < 0 or end < start or end > len(source):
        return text, False
    new_text = str(replacement or "")
    if source[start:end] == new_text:
        return text, False
    return source[:start] + new_text + source[end:], True


def issues_for_revision(issues: List[Issue]) -> List[Dict[str, Any]]:
    return [
        {
            "code": issue.code,
            "message": issue.message,
            "paragraph": issue.paragraph,
            "evidence": issue.evidence,
            "suggestion": issue.suggestion,
        }
        for issue in issues
        if issue.paragraph is not None
    ]
