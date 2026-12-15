# ainovel/quality/reviser.py
# -*- coding: utf-8 -*-
"""只改问题 span 的修订：把命中段落交给主笔改写，再按段号原地替换。

v0.7.1 防重复/防切坏引号：
- 段落级去重：新段落与原文其它段、与本次已插入段完全相同就拒绝；
- 引号必须成对（“”「」『』与英文双引号），否则整段修订作废、保留原文；
- span 偏移校验：调用方传入 expected 原文，段号与内容对不上就放弃本次修订；
- 同一段最多改一次（already 集合由调用方跨轮维护）。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..domain import Issue
from .style import split_paragraphs

_WS_RE = re.compile(r"\s+")
_QUOTE_PAIRS = (("“", "”"), ("「", "」"), ("『", "』"))


def quotes_balanced(text: str) -> bool:
    """中文引号必须成对，英文双引号数量必须为偶数。"""
    body = text or ""
    for left, right in _QUOTE_PAIRS:
        if body.count(left) != body.count(right):
            return False
    return body.count('"') % 2 == 0


def _norm(text: str) -> str:
    return _WS_RE.sub("", text or "")


def dedupe_paragraphs(text: str) -> Tuple[str, int]:
    """去掉完全重复的段落（保留首次出现），返回 (新文本, 删除段数)。"""
    paragraphs = [para for _start, _end, para in split_paragraphs(text)]
    if len(paragraphs) < 2:
        return text, 0
    seen = set()
    kept: List[str] = []
    for para in paragraphs:
        key = _norm(para)
        if key in seen:
            continue
        seen.add(key)
        kept.append(para)
    removed = len(paragraphs) - len(kept)
    if not removed:
        return text, 0
    return "\n\n".join(kept), removed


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


def apply_revisions(
    text: str,
    revised: List[Dict[str, Any]],
    *,
    expected: Optional[Dict[int, str]] = None,
    already: Optional[set] = None,
    rejections: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[str, int]:
    """按段号替换正文；返回 (新文本, 实际替换段数)。

    只允许替换已有段落，不允许插入新段或改变段数——保证「只改 span」。
    被拒绝的修订（引号不成对、重复段、span 偏移不符、同段二次修改）会写入
    rejections，调用方负责落盘/降级展示。
    """
    paragraphs = split_paragraphs(text)
    if not paragraphs:
        return text, 0
    updated = [para for _start, _end, para in paragraphs]
    replaced = 0

    def reject(index: Any, reason: str) -> None:
        if rejections is not None:
            rejections.append({"index": index, "reason": reason})

    for item in revised or []:
        if not isinstance(item, dict):
            reject("?", "bad_item")
            continue
        try:
            idx = int(item.get("index"))
        except (TypeError, ValueError):
            reject(item.get("index"), "bad_index")
            continue
        new_text = str(item.get("text") or "").strip()
        if not new_text or idx < 0 or idx >= len(updated):
            reject(idx, "empty_or_out_of_range")
            continue
        if already is not None and idx in already:
            reject(idx, "already_revised")
            continue
        if expected is not None and idx not in expected:
            reject(idx, "not_targeted")
            continue
        if expected is not None and idx in expected and updated[idx] != expected[idx]:
            reject(idx, "span_mismatch")
            continue
        if new_text == updated[idx]:
            continue
        if not quotes_balanced(new_text):
            reject(idx, "unbalanced_quotes")
            continue
        key = _norm(new_text)
        if any(_norm(other) == key for other_idx, other in enumerate(updated) if other_idx != idx):
            reject(idx, "duplicate_paragraph")
            continue
        updated[idx] = new_text
        replaced += 1
        if already is not None:
            already.add(idx)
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
