# ainovel/quality/detector.py
# -*- coding: utf-8 -*-
"""第三层「检测评分」：把规则层指标压成一个 0–100 的 AI 味分数。

分数越低越像人写。它不替代规则检查与 LLM 评审，而是给去 AI 味闭环一个
可比较的收敛目标：每轮修订前后各算一次，写进 drafts/NNNN.style.json。

评分来源（全部可解释、可定位到段落）：
- 禁用词 / 说明文连接词命中数；
- 平均句长超标、短句占比不足；
- 比喻密度、段首重复、连续同主语；
- 章末升华句；
- 典型 AI 腔正则（「不是……而是」「空气中弥漫着」等）。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from ..domain import Issue
from .style import _locate, _sentence_len, _sentence_at, split_paragraphs, split_sentences

AI_PATTERNS = (
    (r"不是[^，。！？]{1,14}[，,]?\s*而是", "不是……而是"),
    (r"仿佛在(诉说|低语|嘲笑)", "仿佛在诉说"),
    (r"空气中(弥漫|飘散)着", "空气中弥漫着"),
    (r"(眼(神|底|中)|眸子里)(闪过|掠过|划过)", "眼底闪过"),
    (r"嘴角(勾起|扬起|浮现)", "嘴角勾起"),
    (r"若有若无", "若有若无"),
    (r"意味深长", "意味深长"),
    (r"不易察觉", "不易察觉"),
    (r"命运的(齿轮|安排)", "命运的齿轮"),
    (r"这一刻", "这一刻"),
    (r"令人(不禁|不由)", "令人不禁"),
    (r"如同一道", "如同一道"),
)


def _ai_hits(text: str) -> List[Dict[str, Any]]:
    hits: List[Dict[str, Any]] = []
    for pattern, label in AI_PATTERNS:
        for match in re.finditer(pattern, text or ""):
            hits.append({"label": label, "pos": match.start()})
    return hits


def _paragraphs_of(paragraphs, positions: List[int]) -> List[int]:
    found: List[int] = []
    for pos in positions:
        idx, _start = _locate(paragraphs, pos)
        if idx not in found:
            found.append(idx)
    return found


def measure(text: str, profile: Dict[str, Any],
            issues: Optional[List[Issue]] = None) -> Dict[str, Any]:
    """计算文风指标与 AI 味分数；issues 用于把规则层命中计入评分。"""
    text = text or ""
    sentences = split_sentences(text)
    lengths = [_sentence_len(sentence) for _start, _end, sentence in sentences]
    chars = max(1, len(text))
    paragraphs = split_paragraphs(text)

    avg_len = round(sum(lengths) / len(lengths), 2) if lengths else 0.0
    short_limit = int(profile.get("short_sentence_len") or 12)
    short_ratio = round(
        sum(1 for length in lengths if length <= short_limit) / len(lengths), 4
    ) if lengths else 0.0

    banned = list(profile.get("banned_words") or [])
    connectors = list(profile.get("banned_connectors") or [])
    banned_positions: List[int] = []
    for word in banned:
        banned_positions.extend(match.start() for match in re.finditer(re.escape(word), text))
    connector_positions: List[int] = []
    for word in connectors:
        connector_positions.extend(match.start() for match in re.finditer(re.escape(word), text))

    markers = list(profile.get("metaphor_markers") or ["像", "如同", "仿佛", "好似", "宛如", "似的"])
    metaphor_count = sum(len(re.findall(re.escape(marker), text)) for marker in markers)
    metaphor_density = round(metaphor_count / chars * 1000, 2)

    ai_hits = _ai_hits(text)
    uplift_patterns = list(profile.get("uplift_patterns") or [])
    last_para = paragraphs[-1][2] if paragraphs else ""
    last_sentence = (split_sentences(last_para)[-1][2] if split_sentences(last_para) else last_para)
    uplift_hit = next((p for p in uplift_patterns if p in last_sentence), "")

    # 情绪直说：禁用词 + 升华套句按千字频率给分，长文里偶发一两处不再直接判死
    emotion_positions = list(banned_positions)
    for pattern in uplift_patterns:
        emotion_positions.extend(m.start() for m in re.finditer(re.escape(pattern), text))
    emotion_density = round(len(emotion_positions) / chars * 1000, 2)

    style_codes: Dict[str, int] = {}
    for issue in issues or []:
        if issue.kind in ("style", "detect"):
            style_codes[issue.code] = style_codes.get(issue.code, 0) + 1

    max_avg = float(profile.get("max_avg_sentence_len") or 34)
    min_short = float(profile.get("min_short_sentence_ratio") or 0.15)
    max_metaphor = float(profile.get("max_metaphor_per_1000") or 3)

    score = 0.0
    score += min(40.0, emotion_density * 8.0)
    score += min(16.0, len(connector_positions) * 8.0)
    score += min(24.0, len(ai_hits) * 8.0)
    if lengths and avg_len > max_avg:
        score += min(20.0, (avg_len / max_avg - 1) * 40.0)
    if lengths and short_ratio < min_short:
        score += min(20.0, (min_short - short_ratio) / max(min_short, 0.01) * 25.0)
    if metaphor_density > max_metaphor:
        score += min(15.0, (metaphor_density / max_metaphor - 1) * 20.0)
    score += min(12.0, style_codes.get("style.repeated_opener", 0) * 6.0)
    score += min(12.0, style_codes.get("style.same_subject_run", 0) * 6.0)
    if uplift_hit:
        score += 15.0
    score = int(max(0, min(100, round(score))))

    signals: List[Dict[str, Any]] = []
    if banned_positions:
        signals.append({"code": "detect.banned_word", "count": len(banned_positions),
                        "paragraphs": _paragraphs_of(paragraphs, banned_positions)[:3]})
    if emotion_positions:
        signals.append({"code": "detect.emotion_direct", "value": emotion_density,
                        "count": len(emotion_positions),
                        "paragraphs": _paragraphs_of(paragraphs, emotion_positions)[:3]})
    if connector_positions:
        signals.append({"code": "detect.connector", "count": len(connector_positions),
                        "paragraphs": _paragraphs_of(paragraphs, connector_positions)[:3]})
    if ai_hits:
        signals.append({"code": "detect.ai_phrase", "count": len(ai_hits),
                        "labels": sorted({hit["label"] for hit in ai_hits}),
                        "paragraphs": _paragraphs_of(paragraphs, [h["pos"] for h in ai_hits])[:3]})
    if lengths and avg_len > max_avg:
        signals.append({"code": "detect.long_sentences", "value": avg_len, "limit": max_avg})
    if lengths and short_ratio < min_short:
        signals.append({"code": "detect.short_ratio", "value": short_ratio, "limit": min_short})
    if metaphor_density > max_metaphor:
        signals.append({"code": "detect.metaphor_density", "value": metaphor_density, "limit": max_metaphor})
    if uplift_hit:
        signals.append({"code": "detect.uplift_ending", "label": uplift_hit})

    return {
        "score": score,
        "level": "low" if score <= 20 else ("medium" if score <= 45 else "high"),
        "chars": chars,
        "sentences": len(sentences),
        "avg_sentence_len": avg_len,
        "short_ratio": short_ratio,
        "banned_hits": len(banned_positions),
        "emotion_direct_per_1000": emotion_density,
        "connector_hits": len(connector_positions),
        "metaphor_count": metaphor_count,
        "metaphor_density": metaphor_density,
        "ai_phrase_hits": len(ai_hits),
        "uplift_hit": uplift_hit,
        "style_issues": len(issues or []),
        "signals": signals,
    }


def detection_issues(text: str, profile: Dict[str, Any]) -> List[Issue]:
    """把检测信号转成可定位到段落的问题，供修订环节只改问题 span。"""
    paragraphs = split_paragraphs(text)
    if not paragraphs:
        return []
    info = measure(text, profile)
    issues: List[Issue] = []
    seen: set = set()

    for signal in info.get("signals") or []:
        code = signal["code"]
        for paragraph in signal.get("paragraphs") or []:
            key = (code, paragraph)
            if key in seen:
                continue
            seen.add(key)
            start, end, para = paragraphs[paragraph]
            evidence = _sentence_at(text, start)
            if code == "detect.ai_phrase":
                message = "AI 腔套句：" + "、".join(signal.get("labels") or [])
            elif code == "detect.banned_word":
                message = f"禁用词命中 {signal.get('count')} 处"
            elif code == "detect.connector":
                message = "说明文连接词命中"
            else:
                message = "段落节奏或句式偏 AI 腔"
            issues.append(Issue(
                code=code,
                kind="detect",
                severity="minor",
                message=message,
                paragraph=paragraph,
                span=[int(start), int(end)],
                evidence=evidence[:120],
                suggestion="删掉套句，改成具体动作、器物或台词",
                source="style_detector",
            ))
    return issues
