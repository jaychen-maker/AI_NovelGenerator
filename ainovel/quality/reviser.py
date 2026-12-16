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
from ..util import count_cjk_words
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


def _cjk_only(text: str) -> str:
    return "".join(ch for ch in _norm(text) if "\u4e00" <= ch <= "\u9fff")


def _ngrams(text: str, n: int = 3) -> set:
    chars = _cjk_only(text)
    if len(chars) < n:
        return set()
    return {chars[index:index + n] for index in range(len(chars) - n + 1)}


def _lcs_length(left: str, right: str, cap: int = 40) -> int:
    """最长公共子串长度；达到 cap 提前返回，避免长段比较过慢。"""
    a, b = _cjk_only(left), _cjk_only(right)
    if not a or not b:
        return 0
    previous = [0] * (len(b) + 1)
    best = 0
    for i in range(1, len(a) + 1):
        current = [0] * (len(b) + 1)
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                current[j] = previous[j - 1] + 1
                if current[j] > best:
                    best = current[j]
                    if best >= cap:
                        return best
        previous = current
    return best


def near_duplicate(left: str, right: str, *, threshold: float = 0.8, min_lcs: int = 40) -> bool:
    """段级近似重复：3-gram Jaccard ≥ threshold 或最长公共子串 ≥ min_lcs 字。"""
    if not left or not right:
        return False
    if _norm(left) == _norm(right):
        return True
    lcs = _lcs_length(left, right, cap=min_lcs)
    if lcs >= min_lcs:
        return True
    left_grams, right_grams = _ngrams(left), _ngrams(right)
    if not left_grams or not right_grams:
        return False
    union = left_grams | right_grams
    return bool(union) and len(left_grams & right_grams) / len(union) >= threshold


def _similarity(left: str, right: str) -> float:
    """段落相似度（0–1）：完全相同为 1，否则取 3-gram Jaccard。"""
    if _norm(left) == _norm(right):
        return 1.0
    left_grams, right_grams = _ngrams(left), _ngrams(right)
    union = left_grams | right_grams
    if not union:
        return 0.0
    return round(len(left_grams & right_grams) / len(union), 4)


def duplicate_ratio(piece: str, existing: str, *, threshold: float = 0.8,
                    min_lcs: int = 40) -> float:
    """v0.7.7：piece 中与 existing 重复的段落字数占比（0–1）。"""
    piece_paragraphs = [para for _s, _e, para in split_paragraphs(piece or "")]
    existing_paragraphs = [para for _s, _e, para in split_paragraphs(existing or "")]
    total = sum(max(1, len(_norm(para))) for para in piece_paragraphs)
    if not total or not existing_paragraphs:
        return 0.0
    duplicated = 0
    for para in piece_paragraphs:
        if any(near_duplicate(para, other, threshold=threshold, min_lcs=min_lcs)
               for other in existing_paragraphs):
            duplicated += max(1, len(_norm(para)))
    return round(duplicated / total, 4)


def max_similarity(piece: str, existing: str) -> float:
    """v0.7.8：piece 与 existing 各段之间的最高相似度（0–1）。"""
    piece_paragraphs = [para for _s, _e, para in split_paragraphs(piece or "")]
    existing_paragraphs = [para for _s, _e, para in split_paragraphs(existing or "")]
    best = 0.0
    for para in piece_paragraphs:
        for other in existing_paragraphs:
            best = max(best, _similarity(para, other))
    return round(best, 4)


def duplicate_groups(text: str, *, threshold: float = 0.8, min_lcs: int = 40,
                     external: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """v0.7.7：列出重复段落组（保留段 + 重复段），供合并改写用。"""
    paragraphs = [para for _start, _end, para in split_paragraphs(text)]
    if not paragraphs:
        return []
    pool = list(external or [])
    rows: List[Dict[str, Any]] = []
    for index, para in enumerate(paragraphs):
        matched = None
        for other_index in range(index):
            if near_duplicate(para, paragraphs[other_index], threshold=threshold, min_lcs=min_lcs):
                matched = other_index
                break
        if matched is None:
            for other in pool:
                if near_duplicate(para, other, threshold=threshold, min_lcs=min_lcs):
                    matched = "external"
                    break
        if matched is not None:
            rows.append({"index": index, "keep": matched,
                         "similarity": _similarity(para, paragraphs[matched])
                         if isinstance(matched, int) else 1.0,
                         "text": para})
    return rows


def dedupe_with_report(text: str, *, threshold: float = 0.8, min_lcs: int = 40,
                       external: Optional[List[str]] = None,
                       max_ratio: float = 0.2) -> Tuple[str, List[Dict[str, Any]], bool]:
    """v0.7.8：去重并留痕；删除字数占全章比例超过 max_ratio 时只删相似度最高的一段。

    上限按「被删段落字数 / 全章字数」计算（limit_basis=words），不再按段落数：
    删一段却占全章 31% 时同样判 capped，交给调用方合并或人工复核。
    返回 (新文本, 删除明细, 是否触发上限)。明细含段号、字数、相似度、原因、动作。
    """
    paragraphs = [para for _start, _end, para in split_paragraphs(text)]
    if not paragraphs:
        return text, [], False
    pool = list(external or [])
    kept: List[str] = []
    removals: List[Dict[str, Any]] = []
    for index, para in enumerate(paragraphs):
        matched: Optional[Tuple[str, str]] = None
        for other in pool:
            if near_duplicate(para, other, threshold=threshold, min_lcs=min_lcs):
                matched = (other, "external")
                break
        if matched is None:
            for other in kept:
                if near_duplicate(para, other, threshold=threshold, min_lcs=min_lcs):
                    matched = (other, "duplicate")
                    break
        if matched is not None:
            removals.append({
                "index": index,
                "words": count_cjk_words(para),
                "similarity": _similarity(para, matched[0]),
                "reason": matched[1],
                "action": "remove",
                "text": para[:60],
            })
            continue
        kept.append(para)
    if not removals:
        return text, [], False
    total_words = sum(count_cjk_words(para) for para in paragraphs) or 1
    removed_ratio = round(sum(row["words"] for row in removals) / total_words, 4)
    capped = removed_ratio > max_ratio
    dropped = {row["index"] for row in removals}
    if capped:
        # 不许把一章删空：只保留相似度最高的一段删除，其余交给合并/人工复核
        best = max(removals, key=lambda row: row["similarity"])
        dropped = {best["index"]}
        removals = [{**best, "reason": f"{best['reason']}:capped"}]
    new_text = "\n\n".join(para for index, para in enumerate(paragraphs) if index not in dropped)
    return new_text, removals, capped


def dedupe_paragraphs(text: str, *, threshold: float = 0.8, min_lcs: int = 40,
                      external: Optional[List[str]] = None) -> Tuple[str, int]:
    """去掉完全重复与近似重复段落（保留首次出现），返回 (新文本, 删除段数)。"""
    new_text, removals, _capped = dedupe_with_report(
        text, threshold=threshold, min_lcs=min_lcs, external=external, max_ratio=1.0)
    return new_text, len(removals)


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
    blocked: Optional[List[str]] = None,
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
        if any(near_duplicate(new_text, other) for other_idx, other in enumerate(updated)
               if other_idx != idx):
            reject(idx, "duplicate_paragraph")
            continue
        if any(near_duplicate(new_text, other) for other in (blocked or [])):
            reject(idx, "cross_chapter_duplicate")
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
